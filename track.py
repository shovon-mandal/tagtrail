"""
TagTrail - the path and the distance of a GPS tracker.

Every fix of a GPS tracker is the bike's own position, and every metre it rides has to count. This module turns
its fixes into a path whose points carry `m`, the metres of road since the point before:

  1. only real fixes: no mobile-tower guesses, no wild jumps
  2. standing still adds nothing: a parked bike's GPS wobbles by a few metres all day
  3. every movement counts, measured from the exact spot where the bike last was
  4. between two fixes the bike follows a road, not a straight line: a turn is worked out from the
     direction and the speed the tracker reports at both ends, and when the fixes are far apart
     the length of the road itself is used (roads.py asks the road service for it)
  5. where the tracker was silent (the first metres of a ride, no network) the way between the two
     spots is counted too, and marked as filled in. Silent for long, it is the backup tag that tells
     where the bike went (tagpath.fill): an estimate, marked with `by`

journey() is what every screen uses: the same `m` is added up for a day, its rides, the month and the
garage, so they always agree. A tag is measured by tagpath.py: with the bike, or along the roads between its reports.
"""
import datetime
import json
import math
import threading
import time

import analysis

VERSION = 4             # raise it when the measuring changes: stored days are then measured again

STILL_KMH = 5.0         # slower than this may be GPS wobble: only a real change of place counts
MOVE_KMH = 8.0          # this fast is riding
STAND_S = 120           # standing this long: a few metres of drift are no departure
STEP_M = 20.0           # slow or just stopped: this far from the last spot is movement
STAND_M = 60.0          # ... and this far when it had been standing for a while
WOBBLE_M = 5.0          # usual error of one fix, for judging directions
SILENT_S = 60           # no fix for longer than this on the way: that stretch is filled in
CLOSE_S, CLOSE_M = 15, 250      # fixes this close together show every turn: the road service is not needed
DETOUR = 1.25           # how much longer than the straight line a way through town usually is
START_KMH = 15.0        # pulling away and the first streets, for the time at which it must have left
RIDE_GAP_S = 300        # standing this long ends a ride
QUIET_S = 2700          # a parked tracker is heard every 15 to 30 minutes: silent for longer, it may be off or without network
JUMP = 2.5              # a jump the bike can not have made weighs as much as so many fixes: up to five wrong ones
LOOK = 8                # in a row are left out, and the last right one is looked for so many fixes back


def _speed(p):
    v = p.get("speed")
    return float(v) if isinstance(v, (int, float)) else None


def course(p):
    """Direction of travel in degrees, None when the bike is too slow for it to mean anything."""
    v, c = _speed(p), p.get("course")
    return float(c) if isinstance(c, (int, float)) and v is not None and v >= MOVE_KMH else None


def dist(a, b):
    """Metres between two spots on the WGS84 ellipsoid, which is what GPS coordinates refer to. (A round
    earth is 0.4 % too long along a north-south road in Bangladesh and 0.2 % too short along an east-west one.)"""
    la = math.radians((a["lat"] + b["lat"]) / 2)
    w = 1 - 0.00669437999 * math.sin(la) ** 2
    n = 6378137.0 / math.sqrt(w)
    return math.hypot(math.radians(b["lat"] - a["lat"]) * n * 0.99330562 / w,
                      math.radians(b["lon"] - a["lon"]) * n * math.cos(la))


def line_metres(coords):
    """Length of a line of [lat, lon] pairs, measured the same way."""
    p = [{"lat": x[0], "lon": x[1]} for x in coords]
    return sum(dist(a, b) for a, b in zip(p, p[1:]))


def bearing(a, b):
    """Compass direction from a to b, degrees."""
    k = math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return math.degrees(math.atan2((b["lon"] - a["lon"]) * k, b["lat"] - a["lat"])) % 360


def _turn(a, b):
    """Signed angle from direction a to direction b, -180 .. 180."""
    return (b - a + 180) % 360 - 180


# ---------------------------------------------------------------- 1. real fixes only
def _reachable(a, b, vmax, woke=False):
    """Can the bike have gone from fix a to fix b? Between two close fixes the tracker's own speed
    says how far it can have come; over a longer time only the top speed does. `woke`: a is one of the first
    fixes after a silence, when a GPS is often still far off, so it has to fit well."""
    d = dist(a, b)
    if d <= 60:
        return True
    dt, top = max(1, b["ts"] - a["ts"]), vmax * 1.1
    va, vb = _speed(a), _speed(b)
    if dt <= 40 and va is not None and vb is not None:
        top = min(top, 1.3 * max(va, vb) + 7 if woke else 1.5 * max(va, vb) + 35)
    return d <= top / 3.6 * dt + 40


def _blip(a, p, b):
    """One wrong fix: p lies away from a and b although the bike stood still, or going there and back
    would take a speed the tracker did not have."""
    if b["ts"] - a["ts"] > 600:
        return False
    d1, d2 = dist(a, p), dist(p, b)
    if min(d1, d2) < 35:
        return False
    sp = [_speed(x) for x in (a, p, b)]
    if None in sp:
        return False
    d0, top = dist(a, b), max(sp)
    if top < STILL_KMH and d0 < 0.5 * min(d1, d2):
        return True
    return d1 + d2 > 1.6 * d0 + 60 and (d1 + d2) / max(1, b["ts"] - a["ts"]) * 3.6 > 1.4 * top + 15


def _repeated(pts):
    """A tracker that has lost its satellites goes on sending its last spot. Those are no fixes: riding, a bike is
    never at exactly the same spot twice, and standing there it can not be far away a moment later."""
    out, k = [], 0
    while k < len(pts):
        j = k
        while j + 1 < len(pts) and pts[j + 1]["lat"] == pts[k]["lat"] and pts[j + 1]["lon"] == pts[k]["lon"]:
            j += 1
        out.append(pts[k])
        if j > k:
            riding = min(_speed(p) or 0 for p in pts[k:j + 1]) >= MOVE_KMH and pts[j]["ts"] - pts[k]["ts"] <= RIDE_GAP_S
            if not riding and (j + 1 == len(pts) or _reachable(pts[j], pts[j + 1], 60)):
                out += pts[k + 1:j + 1]
        k = j + 1
    return out


def _doubted(pts):
    """The fixes the tracker itself calls not valid: usually its last spot once more, or a guess from the mobile
    towers. Some trackers say it of good fixes too, with few satellites in sight: a stretch of them is real when
    it leads on just as fast as they say."""
    out, k = [], 0
    while k < len(pts):
        j = k
        while j < len(pts) and (pts[j].get("extra") or {}).get("valid") is False:
            j += 1
        if j == k:
            out.append(pts[k])
            k += 1
            continue
        run, way, told = pts[k:j], 0.0, 0.0
        for a, b in zip(run, run[1:]):
            if b["ts"] - a["ts"] <= SILENT_S:
                way += dist(a, b)
                told += ((_speed(a) or 0) + (_speed(b) or 0)) / 7.2 * (b["ts"] - a["ts"])
        if told >= 200 and .6 <= way / told <= 1.5:
            out += run
        k = j
    return out


def _chain(pts, vmax, reach=None):
    """The fixes that lead from one to the next. A few wrong ones in a row, which the bike can not have been at,
    are left out; a longer run is real, and then the jump to it is what the tracker missed.
    reach(a, b): can it have come from a to b? (tagpath.py has its own answer for the reports of a tag.)"""
    best, came = [], []                             # the most fixes that lead to this one, and the one before it
    silent = [True] + [b["ts"] - a["ts"] > RIDE_GAP_S for a, b in zip(pts, pts[1:])]

    def leads(j, i):
        return reach(pts[j], pts[i]) if reach else _reachable(pts[j], pts[i], vmax, silent[j] or j > 0 and silent[j - 1])
    for i in range(len(pts)):
        if i and leads(i - 1, i):
            best.append(best[i - 1] + 1)
            came.append(i - 1)
            continue
        most, k = 0.0, None
        for j in range(i - 1, max(-1, i - 1 - LOOK), -1):
            n = best[j] - (0 if j < i - 1 and leads(j, i) else JUMP)
            if n > most:
                most, k = n, j
        best.append(most + 1)
        came.append(k)
    k = max(range(max(0, len(pts) - LOOK), len(pts)), key=lambda i: best[i], default=None)     # the newest fix jumped:
    runs, later = [], None                                                                      # wait for the next ones
    while k is not None:                            # newest first, a new run at every jump and where fixes were left out
        if later is None or k < later - 1 or not leads(k, later):
            runs.append([])
        runs[-1].append(pts[k])
        k, later = came[k], k
    out = runs[0] if runs else []
    for n in range(1, len(runs)):                   # it stood far away for a while and was back at once: it never was there
        run = runs[n]
        if n + 1 < len(runs) and max(_speed(p) or 0 for p in run) < MOVE_KMH and dist(runs[n + 1][0], out[-1]) <= 100:
            continue
        out += run
    return out[::-1]


def good_fixes(points, max_speed_kmh=120):
    """The tracker's real fixes in time order, one per second."""
    one = []
    for p in sorted(analysis.geo_points(points), key=lambda p: p["ts"]):
        if one and one[-1]["ts"] == p["ts"]:        # the same second twice (a WHERE# answer): keep the fuller one
            if p.get("course") is not None and one[-1].get("course") is None:
                one[-1] = p
            continue
        one.append(p)
    out = []
    for p in _chain(_repeated(_doubted(one) or one), max_speed_kmh):
        while len(out) >= 2 and _blip(out[-2], out[-1], p):
            out.pop()
        out.append(p)
    return out


# ---------------------------------------------------------------- 2, 3. the spots the bike really was at
def _moved(cur, p, d, later):
    """Has the bike left the spot `cur`, or does its GPS only wobble there?"""
    v = _speed(p) or 0.0
    stood = cur["ts_end"] - cur["ts"] >= STAND_S or (p.get("extra") or {}).get("ignition") is False and not cur["_rode"] \
        or (cur["_still"] and p["ts"] - cur["ts"] >= STAND_S)
    if v >= MOVE_KMH:
        if d < (15 if stood else 10 if v < 15 else 5):
            return False
        return not stood or not later or dist(cur, later[0]) >= 15      # not one odd reading of a parked bike
    wobble = 1.5 * (p.get("accuracy") or 10)
    if not stood:
        return d >= max(STEP_M, wobble)
    if d < max(STAND_M, 2 * wobble):
        return False
    # it was still and is still, yet elsewhere: pushed, carried, or ridden while the tracker was silent.
    # The next fixes must say the same; a drifting GPS does not stay at one far spot.
    need = 1 if d >= 150 else 2
    return len(later) >= need and all(dist(p, q) <= 0.5 * d and dist(cur, q) >= 0.6 * d for q in later[:need])


def _spots(fixes):
    out, cur = [], None
    for i, p in enumerate(fixes):
        if cur is not None and not _moved(cur, p, dist(cur, p), fixes[i + 1:i + 3]):
            if p["ts"] - cur["ts_end"] > QUIET_S:
                cur["_quiet"] = cur.get("_quiet", []) + [(cur["ts_end"], p["ts"])]
            cur.update(ts_end=p["ts"], _rode=(_speed(p) or 0) >= MOVE_KMH)
            if cur["_still"] and (_speed(p) or 0) < STILL_KMH and dist(cur, p) < STAND_M:     # parked: the middle of its wobble
                cur["_n"] += 1
                cur["lat"] += (p["lat"] - cur["lat"]) / cur["_n"]
                cur["lon"] += (p["lon"] - cur["lon"]) / cur["_n"]
            continue
        cur = dict(p, ts_end=p["ts"], _n=1, _still=(_speed(p) or 0) < STILL_KMH, _rode=(_speed(p) or 0) >= MOVE_KMH)
        out.append(cur)
    return out


# ---------------------------------------------------------------- 4, 5. metres of road between two spots
def _stood(a):
    return a["ts_end"] - a["ts"] > 30


def bends(a, b, d):
    """(shortest, longest, by speed): how far the bike can have come between two spots d metres apart,
    judged by its direction and speed at both ends. A turn on the way makes it longer than the straight
    line: a wide bend a little, a street corner by the two sides of that corner."""
    dt = max(1, b["ts"] - a["ts_end"])
    va, vb = 0.0 if _stood(a) else _speed(a) or 0.0, _speed(b) or 0.0
    by_speed = (va + vb) / 2 / 3.6 * dt
    ca, cb = None if _stood(a) else course(a), course(b)
    if d < 15 or (ca is None and cb is None):
        return d, d, by_speed
    line = bearing(a, b)
    noise = max(12.0, math.degrees(math.atan2(4 * WOBBLE_M, d)))   # a crooked line that the GPS error alone can make
    t1 = None if ca is None else _turn(ca, line)
    t2 = None if cb is None else _turn(line, cb)
    corner = lambda t: d * (math.cos(math.radians(t)) + math.sin(math.radians(t)))
    if t1 is None or t2 is None:                    # it stood at one end: only the other direction is known
        t = min(90.0, abs(t2 if t1 is None else t1))
        return (d, d, by_speed) if t < noise else (d, corner(t), by_speed)
    if abs(t1) < noise and abs(t2) < noise:
        return d, d, by_speed
    whole = abs(t1 + t2)
    if whole > 150:                                 # it turned back somewhere: only the speed can tell how far on
        return d, 2.2 * d + 80, by_speed
    if t1 * t2 > 0:                                 # one turn: both sides of the corner follow from the angles
        half = math.radians(whole / 2)
        return d * half / math.sin(half), d * math.cos(math.radians((t1 - t2) / 2)) / math.cos(half), by_speed
    return d, corner(min(45.0, max(abs(t1), abs(t2)))), by_speed       # two turns that cancel out


def needs_road(a, b, d):
    """Fixes far apart: the length of the road between them tells more than their directions."""
    return d >= 60 and (b["ts"] - a["ts_end"] > CLOSE_S or d > CLOSE_M)


def road_fits(a, b, d, road_m, vmax=120):
    """Can the bike have come from a to b along this road of `road_m` metres? The road service's way is not
    always the one it took (a one-way street, a lane missing on the map), so the tracker's own readings decide."""
    if road_m < 0.9 * d - 25:
        return False                                # shorter than straight: snapped to other roads
    dt = max(1, b["ts"] - a["ts_end"])
    if b["gap_before"]:
        va, vb = 0.0 if _stood(a) else _speed(a) or 0.0, _speed(b) or 0.0
        if road_m / dt * 3.6 > vmax:
            return False
        if min(va, vb) >= MOVE_KMH and dt <= 300:   # riding at both ends: not much more than its speed allows
            return road_m <= min(2.2 * d + 400, 1.6 * (va + vb) / 2 / 3.6 * dt + 100)
        return road_m <= 1.8 * d + 150
    lo, hi, _ = bends(a, b, d)
    if hi <= lo:                                    # straight on by its directions: the road may wind a little
        return road_m <= 1.1 * d + 15
    if road_m <= 1.03 * hi + 10:
        return True
    reach = (1.4 * max(_speed(a) or 0, _speed(b) or 0, 20) + 8) / 3.6 * dt + 20       # more turns than one
    return road_m <= min(1.6 * d + 40, reach)


def step(a, b, d, road_m=None, every=10):
    """Metres of road from spot a to spot b, d metres apart in a straight line. `road_m` is the length of the
    road between them when it is known and fits, `every` the seconds between the tracker's reports."""
    dt = max(1, b["ts"] - a["ts_end"])
    if road_m is not None:
        road_m = max(d, road_m)
    if b["gap_before"]:
        return _filled(a, b, d, dt, road_m, every)
    lo, hi, by_speed = bends(a, b, d)
    m = min(max(by_speed, lo), hi)
    if road_m is None:
        return m
    return (m + road_m) / 2 if hi <= lo or road_m <= 1.03 * hi + 10 else road_m


def _filled(a, b, d, dt, road_m, every):
    """The tracker was silent between a and b: the road between them if it is a sensible way, else the usual
    length of a way through town, together with the speed when the bike was riding at both ends."""
    va, vb = 0.0 if _stood(a) else _speed(a) or 0.0, _speed(b) or 0.0
    # still riding at its last report, then silent for long: the key was turned off (and the GPS with it) a
    # little further on, on average half a reporting interval away
    on = 0.45 * va / 3.6 * every if va >= MOVE_KMH and dt > 300 else 0.0
    if road_m is not None:
        return road_m + on
    if min(va, vb) >= MOVE_KMH and dt <= 300:
        return max(d, (DETOUR * d + 0.85 * (va + vb) / 2 / 3.6 * dt) / 2)
    return d * (DETOUR if d > 60 else 1.0) + on


def _left(a, b):
    """When the bike left spot a. A sleeping GPS only reports again once it is on the way, so the time is
    worked back from there."""
    if not b["gap_before"]:
        return a["ts_end"]
    v = max(START_KMH, 0.6 * (_speed(b) or 0.0)) / 3.6
    return max(a["ts_end"], int(b["ts"] - b["m"] / v))


def leave(a, b, every=10):
    """Notes in spot a when it went on from there to b."""
    a["left"] = _left(a, b)
    # still riding at its last report, and heard of again far from there: it stood somewhere, but not here
    a["_lost"] = b["gap_before"] and not _stood(a) and (_speed(a) or 0) >= MOVE_KMH and b["m"] > (_speed(a) or 0) / 3.6 * every + 500


def usual_gap(fixes):
    """Seconds between two reports while riding (the tracker's own setting), None when it never rode."""
    gaps = sorted(b["ts"] - a["ts"] for a, b in zip(fixes, fixes[1:])
                  if (_speed(a) or 0) >= MOVE_KMH and (_speed(b) or 0) >= MOVE_KMH)
    return gaps[len(gaps) // 2] if gaps else None


def gps_path(points, max_speed_kmh=120, road=None):
    """Fixes -> path points, each with
      m           metres of road since the point before
      ts, ts_end  it was here from the first to the last of these reports
      left        when it went on from here (None: it has not)
      gap_before  the tracker was silent on the way here: that stretch is filled in
      via         the line of the road that was used for m (roads.py), None between close fixes

    road(a, b) gives (metres, line) of the road between two path points, or None."""
    fixes = good_fixes(points, max_speed_kmh)
    out = _spots(fixes)
    every = usual_gap(fixes) or 10
    silent = max(SILENT_S, min(300, 2.5 * every))       # for a tracker that reports every minute, too
    for k, p in enumerate(out):
        p.update(m=0.0, gap_before=False, left=None, via=None, _lost=False)
        if not k:
            continue
        a, d = out[k - 1], dist(out[k - 1], p)
        p["gap_before"] = p["ts"] - a["ts_end"] > silent
        length, line = (road(a, p) if road and needs_road(a, p, d) else None) or (None, None)
        if length is not None and not road_fits(a, p, d, length, max_speed_kmh):
            length = line = None
        p["m"], p["via"] = step(a, p, d, length, min(60, every)), line
        leave(a, p, every)
    return out


def standing(c, device_id, n=40):
    """Where the tracker is now: standing still, the middle of its fixes there (a single one can be ten metres
    off); on the way, its newest fix. `ts_end` is when it was last heard there. None without a real fix."""
    import db
    pts = db.points_around(c, device_id, int(time.time()) + 86400, -n)
    if not pts:
        return None
    spot, new = gps_path(pts)[-1], good_fixes(pts)[-1]
    return spot if dist(spot, new) <= 35 else dict(new, ts_end=new["ts"])


def line(path):
    """The path for drawing, [[lat, lon, ts], ...], along the roads that were used for its length."""
    out = []
    for p in path:
        out += [[*xy, p["ts"]] for xy in json.loads(p.get("via") or "[]")] + [[p["lat"], p["lon"], p["ts"]]]
    return out


def metres(path, a=None, z=None):
    """Distance along the path: all of it, or the steps that ended after a and up to z."""
    return sum(p["m"] for p in path if (a is None or p["ts"] > a) and (z is None or p["ts"] <= z))


# ---------------------------------------------------------------- stops and rides, from the path
def stops(path, radius_m=60.0, min_minutes=10.0, until=None):
    """Where the bike stood for at least `min_minutes`, from its arrival until it left again. Its GPS sleeps
    with the engine off, so the reports alone would end most stops the moment they began."""
    spans = []
    for k, p in enumerate(path):
        end = p["left"] if p.get("left") is not None else max(p["ts_end"], until or 0) if k == len(path) - 1 else p["ts_end"]
        if p.get("_lost"):
            end = p["ts_end"]
        spans.append((p["ts"], end))
    out, k = [], 0
    while k < len(path):
        start, end = spans[k]
        if end <= start:
            k += 1
            continue
        here, last, j = k, k, k + 1                 # the longest stand of this stop, its last one
        while j < len(path) and dist(path[here], path[j]) <= radius_m:
            if spans[j][1] > spans[j][0]:
                last, end = j, spans[j][1]
                if end - spans[j][0] > spans[here][1] - spans[here][0]:
                    here = j
            j += 1
        if end - start >= min_minutes * 60:
            out.append({"lat": path[here]["lat"], "lon": path[here]["lon"], "start": start, "end": end,
                        "minutes": round((end - start) / 60)})
            k = last + 1
        else:
            k += 1
    return out


def rides(path, min_m=200):
    """The rides, from the movement alone: from leaving one spot to standing at another for five minutes. For a tracker
    that does not say with its positions whether the engine runs. [{on, off, m, tag_m: so much of it told by the backup tag}]"""
    out = []
    for a, b in zip(path, path[1:]):
        left = a["left"] or a["ts_end"]
        if not out or (a["ts_end"] if a.get("_lost") else left) - a["ts"] >= RIDE_GAP_S:       # (_lost: it stood somewhere else)
            out.append({"on": left, "off": b["ts"], "m": 0.0, "tag_m": 0.0})
        out[-1]["off"] = b["ts"]
        out[-1]["m"] += b["m"]
        out[-1]["tag_m"] += b["m"] if b.get("by") else 0
    return [r for r in out if r["m"] >= min_m]


# ---------------------------------------------------------------- one device, any stretch of time
LEAD, TAIL = 20, 3      # reports read before and after a day: where the bike came from, and whether it stayed


def midnight(d):
    """Unix time at which this local date begins."""
    return int(datetime.datetime.combine(d, datetime.time()).timestamp())


def pruned(c, d):
    """Are reports of this date deleted by now (Settings > Keep history)?"""
    import db
    kept = db.setting_float(c, "retention_days")
    return kept > 0 and midnight(d) < time.time() - kept * 86400


def mates(s):
    """The tag that is hidden on the bike (Settings > Backup tag), by date: a function, date -> its id or None. A tag that
    is chosen today was somewhere else before, so a change counts from its day on ("backup_tags", see mate_chosen)."""
    now = s.get("backup_tag") or ""
    past = _past_mates(s)
    if not past or past[-1][1] != now:
        past = [["", now]]
    return lambda day: next((tag for since, tag in reversed(past) if since <= day.isoformat()), past[0][1]) or None


def _past_mates(s):
    try:
        return json.loads(s.get("backup_tags") or "[]")
    except ValueError:
        return []


def mate_chosen(s, tag):
    """The setting "backup_tags", [[since this date, tag], ...], once the owner chooses this tag ("": none). `s`: the
    settings before. Changed twice on one day, the last one counts. Nobody knows since when the first one is there."""
    today, past = datetime.date.today().isoformat(), _past_mates(s) or [["", s["backup_tag"]]] * bool(s.get("backup_tag"))
    return json.dumps([x for x in past if x[0] != today] + [[today, tag or ""]])


def whole_day(c, device_id, d):
    """Are all reports of this date still in the database? A day whose reports are deleted keeps the numbers
    that were stored for it. (There may be none: a tracker that was off, a tag that nobody saw. But where older reports
    are deleted, nothing from before this day is left either.)"""
    import gps
    return not pruned(c, d) and (not gps.is_gps(device_id) or bool(c.execute(
        "SELECT 1 FROM points WHERE device_id=? AND ts<? LIMIT 1", (device_id, midnight(d + datetime.timedelta(days=1)))).fetchone()))


def _day_path(c, device_id, a, b, vmax, road, mate=None):
    """The GPS path of one local day [a, b). It starts where the bike stood at midnight, so the first metres
    of the first ride count too; a step belongs to the day in which it ends. `mate`: the tag that is hidden on the same
    bike. It tells where the bike was while the tracker was silent, be it all day."""
    import db
    import tagpath
    pts = db.get_points(c, device_id, a, b - 1)
    heard = any(p["lat"] is not None for p in pts)
    if not heard and not mate:
        return []
    path = gps_path(db.points_around(c, device_id, a, -LEAD) + pts + db.points_around(c, device_id, b, TAIL), vmax, road)
    if mate:
        path = tagpath.fill(c, device_id, mate, path, a, b, road or (lambda a, b: None))
    out = [p for p in path if a <= p["ts"] < b]
    if not heard and not any(p.get("by") for p in out):
        return []
    came = next((p for p in reversed(path) if p["ts"] < a), None)
    if came:
        out.insert(0, dict(came, ts=a, ts_end=max(a, came["ts_end"]), m=0.0, gap_before=False, came=True,
                           left=None if came["left"] is None else max(a, came["left"])))
    if out:
        p = out[-1]
        p["ts_end"] = min(p["ts_end"], b)
        if p["left"] is not None:
            p["left"] = min(p["left"], b)
    return out


_days, _days_lock = {}, threading.Lock()


def ridden(c, device_id, a, b, vmax, asking, missing, mate=None):
    """_day_path() with the roads (roads.py; `asking`: Settings > Measure along roads). Several screens ask for the
    same day, and so does every tag that rode along: the last ones are kept in memory until anything new comes in."""
    import db
    import roads
    key = (db.DB_PATH, device_id, a, vmax, asking, mate)
    now = tuple(c.execute(f"SELECT MAX({k}) FROM {t}").fetchone()[0] for k, t in (("id", "points"), ("rowid", "road_steps")))
    if mate:                                            # (silent for how long by now, and what it answered)
        now += (c.execute("SELECT MAX(rowid) FROM tracker_replies").fetchone()[0], int(time.time()) // 600 if b > time.time() else 0)
    with _days_lock:
        kept = _days.get(key)
    if not kept or kept[0] != now:
        lost = []
        kept = (now, _day_path(c, device_id, a, b, vmax, roads.reader(c, lost) if asking else None, mate), lost)
        with _days_lock:
            _days[key] = kept
            while len(_days) > 4:
                _days.pop(next(iter(_days)))
    missing += kept[2]
    return [dict(p) for p in kept[1]]


def _gps_window(a, b, first, day_path):
    """The days from a to b in one path, each measured by itself (day_path) so that any total is the sum of its
    days. `first` is its first report: it had not moved before that."""
    out, day = [], datetime.date.fromtimestamp(first)
    while midnight(day) <= b:
        for p in day_path(day):
            came = p.pop("came", None)
            if came and out:                            # the spot the day before ended at
                out[-1].update(ts_end=max(out[-1]["ts_end"], p["ts_end"]), left=p["left"])
                if p.get("seen") and not out[-1]["seen"]:       # (of a tag)
                    out[-1]["seen"] = p["seen"]
                continue
            if came:
                p["ts"] = min(a, p["ts"])               # it stood there all the time before its first report
            out.append(p)
        day += datetime.timedelta(days=1)
    k = next((i for i in range(len(out) - 1, -1, -1) if out[i]["ts"] < a), None)
    if k is not None:                                   # where it was at time a
        out = out[k:]
        out[0].update(ts=a, ts_end=max(a, out[0]["ts_end"]), m=0.0, gap_before=False,
                      left=None if out[0]["left"] is None else max(a, out[0]["left"]))
    out = [p for p in out if p["ts"] <= b]
    if out:
        p = out[-1]
        p["ts_end"] = min(p["ts_end"], b)
        p["left"] = None if p["left"] is None else min(p["left"], b)
    return out


def journey(c, device_id, a, b, s=None, radius_m=None, min_minutes=None, road=False):
    """One device from unix time a to b: {"points": its reports, "path", "stops", "m": metres, "filled_m":
    metres of it where the tracker was silent}. A GPS tracker is measured along the road it rode, a tag by
    tagpath.py; "with_m" is the part of its metres that the GPS tracker measured, because it rode with it.
    "missing" lists the steps (a, b) whose road was not looked up yet (roads.py does that).
    "tag_m" is the part of "filled_m" that the backup tag told, an estimate.
    "m" has the owner's km on the days in "own" (set_own_km), or those of the bike's meter ("by_meter": which days these
    are), "own_m" is that part of it, and "gps_m" what was measured on all days: the path, its rides and "filled_m" are
    always the measured ones.
    The metres of the bike are counted like its own meter does (garage.like_meter). `road`: they are the length of the
    road, for what is stored; "fixed_m" is then the part that like_meter() leaves alone."""
    import db
    import garage
    import gps
    s = db.get_settings(c) if s is None else s

    def num(k, default):
        try:
            return float(s.get(k) or default)
        except ValueError:
            return float(default)
    radius_m = num("stop_radius_m", 60) if radius_m is None else radius_m
    min_minutes = num("stop_min_minutes", 10) if min_minutes is None else min_minutes
    vmax, asking = num("path_max_speed_kmh", 120), s.get("road_measure", "1") == "1"
    pts, missing, own, own_m, less = db.get_points(c, device_id, a, b), [], {}, 0.0, 0.0
    geo, bike, hidden = analysis.geo_points(pts), garage.gps_device(c), mates(s)
    mate, next_day = device_id == s.get("backup_tag"), lambda day: midnight(day + datetime.timedelta(days=1))
    first = c.execute("SELECT MIN(ts) FROM points WHERE device_id=? AND lat IS NOT NULL", (device_id,)).fetchone()[0]
    if gps.is_gps(device_id):
        steps = {}

        def day_path(day):
            way = ridden(c, device_id, midnight(day), next_day(day), vmax, asking, missing, hidden(day) if device_id == bike else None)
            steps[day] = [(p["ts"], p["m"]) for p in way]
            return way
        path = _gps_window(a, b, max(a, first), day_path) if first and first <= b else []
        if not geo and not any(p["m"] for p in path):
            path = []                                   # neither the tracker nor the tag has anything to tell
        own = own_km(c, device_id, a, b)
        for day, typed in own.items():
            if day not in steps:                        # no report between a and b, but perhaps before or after
                day_path(day)
            more, instead_of = _own_part(steps[day], day, *typed[:2], a, b)
            own_m, less = own_m + more, less + instead_of
        # it stands where it was last seen, unless it was still riding then
        still = geo and not path[-1].get("tag") and (_speed(path[-1]) or 0) < MOVE_KMH
        found = stops(path, radius_m, min_minutes, min(b, int(time.time())) if still else None)
        of_bike = lambda p: device_id == bike
    else:
        import roads
        import tagpath
        way = roads.reader(c, missing, None if mate else s.get("route_profile") or "bike") if asking else lambda a, b: None
        bikes = lambda day: ridden(c, bike, midnight(day), next_day(day), vmax, asking, [], hidden(day))

        def day_path(day):
            return tagpath.day_path(c, device_id, midnight(day), next_day(day), s, lambda: bikes(day), way)
        path = _gps_window(a, b, max(a, first), day_path) if first and first <= b else []
        found = stops(path, radius_m, min_minutes)
        for day, (typed, at, _) in own_km(c, bike, a, b).items():   # the owner says that the bike rode more, or less
            mine = sum(p["m"] for p in path if p.get("bike") and p["ts"] <= at and datetime.date.fromtimestamp(p["ts"]) == day)
            all_of_it = mine and sum(p["m"] for p in bikes(day) if p["ts"] <= at)
            if mine and all_of_it >= SEEN_M:
                own_m, less = own_m + typed * 1000 * mine / all_of_it, less + mine
        of_bike = lambda p: mate or p.get("bike")
    for st in found:
        st["reports"] = sum(1 for p in geo if st["start"] <= p["ts"] <= st["end"])
        if not st["reports"] and gps.is_gps(device_id) and any(p.get("by") and st["start"] <= p["ts"] <= st["end"] for p in path):
            st["tag"] = True                            # the tracker was silent: only its backup tag tells of it
    x, alone = 1.0 if road else garage.like_meter(c, s), sum(p["m"] for p in path if not of_bike(p))
    if x != 1:
        for p in path:
            p["m"] *= x if of_bike(p) else 1
    m = metres(path)
    return {"points": pts, "path": path, "stops": found, "m": m - less * x + own_m, "gps_m": m, "own_m": own_m, "fixed_m": own_m + alone,
            "own": {d.isoformat(): x[0] for d, x in own.items()}, "by_meter": [d.isoformat() for d, x in own.items() if x[2]],
            "filled_m": sum(p["m"] for p in path if p["gap_before"]), "with_m": sum(p["m"] for p in path if p.get("by") == "gps"),
            "tag_m": sum(p["m"] for p in path if p.get("by")) if gps.is_gps(device_id) else 0.0,
            "missing": missing}


def like_meter(day, x):
    """The numbers of one day as they are stored, km of road -> as the bike's own meter counts them, `x` for one of road.
    Km that the owner typed are that meter's already, and a tag that was not on the bike has no such meter ("fixed_km")."""
    day = dict(day)
    fixed = day.pop("fixed_km", day["km"] if "gps_km" in day else 0)
    if x != 1:
        day.update(road_km=day.get("gps_km", day["km"]), km=round(fixed + (day["km"] - fixed) * x, 2))
        count = lambda d, *keys: {k: round(d[k] * x, 2) for k in keys if d.get(k)}
        day.update(count(day, "gps_km", "with_km", "filled_km", "tag_km"))
        if isinstance(day.get("rides"), list):
            day["rides"] = [{**r, **count(r, "km", "tag_km")} for r in day["rides"]]
    return day


def km(c, device_id, a, b, s=None):
    """Kilometres of road from unix time a to b."""
    return journey(c, device_id, a, b, s)["m"] / 1000


# ---------------------------------------------------------------- the km of a day typed by the owner
SEEN_M = 200            # a day of which the GPS saw less than this cannot say when its km were ridden


def own_km(c, device_id, a, b):
    """The days from unix time a to b whose km the owner typed, or the bike's meter put right (garage.match_meter):
    {date: (km, when it was typed, was it the meter?)}."""
    return {datetime.date.fromisoformat(r["day"]): (r["km"], r["at"], r["auto"] == 1) for r in c.execute(
        "SELECT day, km, at, auto FROM own_km WHERE device_id=? AND day>=? AND day<=? AND auto>=0 ORDER BY day",
        (device_id, datetime.date.fromtimestamp(a).isoformat(), datetime.date.fromtimestamp(b).isoformat()))}


def _own_part(steps, day, km, at, a, b):
    """How much of the km typed for `day` was ridden between a and b, and how many of the GPS's metres it replaces:
    (metres, metres). Up to the moment they were typed the day has just that many km, spread over it the way the
    GPS's own are; what the bike rides later that day comes on top. If the GPS saw nothing of the day, the km count
    at noon: a meter reading of that morning was before the ride, one of that evening after it."""
    before = [(t, m) for t, m in steps if t <= at]
    seen, here = sum(m for _, m in before), sum(m for t, m in before if a <= t <= b)
    share = here / seen if seen >= SEEN_M else a <= min(midnight(day) + 43200, at) <= b
    return share * km * 1000, here


def set_own_km(c, device_id, d, km, at=None, auto=False):
    """The owner corrects the km of a day (the tracker had no network, no power ...); None: the GPS's number again.
    It counts on every screen and for the odometer. The bike's meter ratio is never learnt from such a day. `auto`: it is
    the bike's meter that says so, for what was ridden up to unix time `at` (garage.match_meter)."""
    import garage
    iso, a, z, gone = d.isoformat(), midnight(d), midnight(d + datetime.timedelta(days=1)), pruned(c, d)
    if km is None and auto:
        c.execute("DELETE FROM own_km WHERE device_id=? AND day=?", (device_id, iso))
    else:                                                   # (None is kept as well: then the meter does not change it either)
        c.execute("INSERT OR REPLACE INTO own_km(device_id, day, km, at, auto) VALUES (?,?,?,?,?)",
                  (device_id, iso, km or 0, at or int(time.time()), 1 if auto else 0 if km is not None else -1))
    for table in ("day_cache", "report_cache"):
        if gone:                                            # its other numbers can not be worked out again
            gps = "COALESCE(json_extract(data, '$.gps_km'), json_extract(data, '$.km'))"
            c.execute(f"UPDATE {table} SET data=json_remove(" + (f"json_set(data, '$.km', {gps}), '$.gps_km', '$.fixed_km'" if km is None else
                                                                 f"json_set(data, '$.gps_km', {gps}, '$.km', ?, '$.fixed_km', ?)")
                      + ", '$.by_meter') WHERE device_id=? AND day=?", (() if km is None else (km, km)) + (device_id, iso))
        else:
            c.execute(f"DELETE FROM {table} WHERE {WITH_TAGS} AND day=?", (device_id, iso))
    if device_id == garage.gps_device(c):
        if not gone:
            c.execute("UPDATE garage_log SET day_part=NULL WHERE at>=? AND at<?", (a, z))
        if z <= time.time():
            garage.keep_day_km(c, d)
        garage.put_right_day(c, d)


# ---------------------------------------------------------------- stored days
WITH_TAGS = "(device_id=? OR device_id NOT LIKE 'gps:%')"       # of a tracker: a tag may have ridden with it


def forget(c, device_id, days, roads_only=False):
    """New reports came in for these days (unix times), or `roads_only`: new road lengths. Measure the days
    again when they are asked for. The day after is measured from where this one ended, so it goes too. And with the
    backup tag the days of the bike go, and of all that rode with it: it tells the way where the tracker was silent."""
    import db
    import garage
    import gps
    date, bike = datetime.date.fromisoformat, garage.gps_device(c)
    first = {datetime.date.fromtimestamp(ts) for ts in days}
    isos = sorted({(d + datetime.timedelta(days=n)).isoformat() for d in first for n in ((0,) if roads_only else (0, 1))})
    whose, s = {device_id: isos}, db.get_settings(c)
    if bike and device_id in {s.get("backup_tag"), *(tag for _, tag in _past_mates(s))}:
        whose[bike] = [x for x in isos if whole_day(c, bike, date(x))]
    for did, isos in whose.items():
        for table in ("day_cache", "report_cache", "road_days"):
            c.execute(f"DELETE FROM {table} WHERE {WITH_TAGS if gps.is_gps(did) else 'device_id=?'} AND day IN ({','.join('?' * len(isos))})", (did, *isos))
    for x in whose.get(bike, []):
        c.execute("UPDATE garage_km SET v=0 WHERE day=?", (x,))
        if not roads_only and whole_day(c, bike, date(x)):          # how much of the day was ridden by then
            a = midnight(date(x))
            c.execute("UPDATE garage_log SET day_part=NULL WHERE at>=? AND at<?", (a, midnight(date(x) + datetime.timedelta(days=1))))


def forget_all(c, tags_only=False):
    """A setting changed that the distances depend on. (The numbers of days whose reports are deleted stay.)"""
    whose = " WHERE device_id NOT LIKE 'gps:%'" if tags_only else ""
    c.execute("UPDATE day_cache SET data=json_set(data, '$.v', 0)" + whose)
    c.execute("UPDATE report_cache SET data=json_set(data, '$.v', 0)" + whose)
    c.execute("DELETE FROM road_days" + whose)
    if not tags_only:
        c.execute("UPDATE garage_km SET v=0")
