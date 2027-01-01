"""
TagTrail - the path and the distance of a Bluetooth tag.

A tag has no GPS. It is seen when somebody's phone passes it, and a report says where that PHONE was: usually
20 to 150 metres off, now and then far more, every few minutes in a busy street and not at all for hours. Lines
from report to report are no measure of the way it went: they cut every corner, leave out what happened while
nobody passed, and make a star of a tag that lies still. So:

  1. On the bike. Where the tag was seen beside the GPS tracker, before and after, it rode with it: then the
     tracker's own path and metres count. The backup tag (Settings) is hidden on the bike, so it is there all
     the time, unless it is seen elsewhere again and again. So is a tag that is nearly always seen beside it.
  2. By itself. Reports that are no farther apart than their error allows are one place, and one report
     elsewhere with the next one back again is a wrong one. Between two places the road counts (roads.py). A
     report on the way that lies along that road adds nothing to it; one that does not, makes the road go by it.

day_path() gives the same kind of path as track.gps_path(), so every screen can use it the same way. Its points
also carry
  by      how the way here was measured: "gps" (it rode with the tracker), "road", or "line" (no road known:
          the usual length of a way through town)
  seen    the time of the report that belongs here, None where nobody saw it
"""
import bisect
import datetime
import json
import math
import time

import track

ERROR_M = 30            # no report is better than this: the phone's own GPS, and the way from the phone to the tag
SAME_M = 120            # reports closer than this are one place, however good they are ...
APART_M = 400           # ... and farther than this they never are, however bad
STRAY_M, STRAY_S = 600, 2700    # one report elsewhere, the next one back: this close, or back this soon, it was wrong
STOOD_S = 300           # seen at one place for this long: it was standing there
ALONG_M = 100           # a report on the way may lie this far from the road, and twice its own error
USUAL_KMH, STAY_S = 25, 600     # a way through town is ridden about this fast; a stay is at least this long
FAR_KMH = 60            # ... and no faster than this on average, when the road makes a long detour
FAR_M = 150000          # farther than this no road is looked for: it flew, or was off for days
LEAD, TAIL = 12, 4      # reports read before and after a day: where it was at midnight, and whether it rode along

BESIDE_M = 80           # this close to the tracker, and its own error, it was with it ...
MATE_M = 150            # ... the tag that is hidden on the bike: this close, and twice its own error
BEFORE_S, AFTER_S = 300, 120    # a phone's own position may be some minutes old when it reports a tag
RODE_M = 150            # the tracker went this far between two reports beside it: the tag came along
FAR_N, FAR_S = 3, 600   # the backup tag was off the bike when it was seen elsewhere so often, over so long
KEEP_S = 86400          # the backup tag was not seen since: it counts as on the bike for so long
ASLEEP_S = 32400        # a tracker that usually says nothing for so long while the bike stands: it sleeps until the next ride
DAY_H, SEES_S = 18, 5400        # the hours in which a bike is ridden; where a tag is seen it was for so long before and after
TOLD_PART, UNSEEN_KM, BLIND_KM = .1, 3, 25      # a day told by the tag is off by this part, and by the short trips nobody
                        # saw; so much may it have ridden on a day on which nobody saw the tag either
ALWAYS, ALWAYS_N, ALWAYS_M = .85, 8, 500    # of so many reports so large a part is beside the tracker, at places so far
                        # apart: this tag is on the bike, too, though nobody said so in Settings


def _err(p):
    return max(ERROR_M, min(p.get("accuracy") or 50, 200))


# ---------------------------------------------------------------- by itself: places and the roads between them
def _reach(a, b, vmax):
    """Can the tag have come from report a to report b? Both may be off, and a phone's position a little old."""
    return track.dist(a, b) - 2 * (_err(a) + _err(b)) - 300 <= vmax / 3.6 * max(60, b["ts"] - a["ts"])


def reports(points, vmax=120, max_error_m=200):
    """The reports that can be true, in time order."""
    one = {p["ts"]: p for p in points if p.get("lat") is not None and (p.get("accuracy") or 0) <= max_error_m}
    return [dict(p, seen=p["ts"], sure=False)
            for p in track._chain([one[ts] for ts in sorted(one)], vmax, lambda a, b: _reach(a, b, vmax))]


def _same(a, b):
    """Are these two the same place, as far as their errors can tell?"""
    if a.get("sure") and b.get("sure"):
        return track.dist(a, b) <= ERROR_M
    return track.dist(a, b) <= max(SAME_M, min(APART_M, 2 * math.hypot(_err(a), _err(b))))


def _places(seen):
    """Reports -> the places it was at, each the average of its reports (a good one counts more). A spot that the
    GPS tracker knows is `sure`: it stays where it is."""
    out = []
    for i, p in enumerate(seen):
        here, nxt = out[-1] if out else None, seen[i + 1] if i + 1 < len(seen) else None
        if here and _same(here, p):
            if p["sure"]:
                here.update(lat=p["lat"], lon=p["lon"], accuracy=p["accuracy"], sure=True)
            elif not here["sure"]:
                w = 1 / _err(p) ** 2
                here["_w"] += w
                here["lat"] += (p["lat"] - here["lat"]) * w / here["_w"]
                here["lon"] += (p["lon"] - here["lon"]) * w / here["_w"]
                here["accuracy"] = max(ERROR_M, here["_w"] ** -.5)
            here["ts_end"], here["seen"] = p["ts"], here["seen"] or p["seen"]
        elif not (here and nxt and not p["sure"] and not p.get("own_report") and _same(here, nxt)
                  and (track.dist(here, p) < STRAY_M or nxt["ts"] - here["ts_end"] < STRAY_S)):
            out.append(dict(p, ts_end=p["ts"], _w=1 / _err(p) ** 2))
    return out


def _along(p, line, start=0.0):
    """(metres from p to this line, metres along the line to there), looked for from `start` metres on."""
    k = math.cos(math.radians(p["lat"]))
    best, at = None, 0.0
    for a, b in zip(line, line[1:]):
        ax, ay, bx, by = (a[1] - p["lon"]) * k, a[0] - p["lat"], (b[1] - p["lon"]) * k, b[0] - p["lat"]
        dx, dy = bx - ax, by - ay
        n = dx * dx + dy * dy
        long = math.sqrt(n) * 111195
        if at + long >= start:
            f = min(1.0, max(0.0, -(ax * dx + ay * dy) / n)) if n else 0.0
            f = max(f, (start - at) / long if long else 0.0)
            d = math.hypot(ax + f * dx, ay + f * dy) * 111195
            if best is None or d < best[0] - 1:
                best = (d, at + f * long)
        at += long
    return best or (0.0, start)


def _cut(line, metres):
    """The line cut `metres` from its start: (what lies before, the spot, what lies after)."""
    at = 0.0
    for i, (a, b) in enumerate(zip(line, line[1:])):
        long = track.line_metres([a, b])
        if at + long >= metres:
            f = (metres - at) / long if long else 0.0
            return line[1:i + 1], [round(a[0] + (b[0] - a[0]) * f, 6), round(a[1] + (b[1] - a[1]) * f, 6)], line[i + 1:-1]
        at += long
    return line[1:-1], line[-1], []


def _trim(p, come, go):
    """One report made the road go to it and back again: out along a street and in along the same one, with no time
    to stay there. It was rather a phone that stood off the road or was wrong about its place: the way turns where
    the two part. `come` is the step to this report, `go` the one after it."""
    n = 0
    while n < min(len(come["via"]), len(go["via"])) and come["via"][-1 - n] == go["via"][n]:
        n += 1
    if n and go["ts"] - come["_from"] - (come["m"] + go["m"]) / (USUAL_KMH / 3.6) <= STAY_S:
        spur, turn = track.line_metres([[p["lat"], p["lon"]], *go["via"][:n]]), go["via"][n - 1]
        come.update(lat=turn[0], lon=turn[1], via=come["via"][:-n], m=max(0.0, come["m"] - spur))
        go.update(via=go["via"][n:], m=max(0.0, go["m"] - spur))


def road_fits(a, b, d, road_m, vmax=120, far=False):
    """Can the tag have come from a to b, d metres apart in a straight line, along this road? (Both ends may be
    off, so the road can be a little shorter than that line.) `far`: also by a road that is much longer than that, the
    next bridge over a river, say, if there was time for it."""
    dt = b["ts"] - a["ts_end"]
    if road_m > 2 * d + 300 and not (far and road_m <= min(4 * d + 300, FAR_KMH / 3.6 * (dt + 120))):
        return False
    return d - 2 * (_err(a) + _err(b)) <= road_m <= vmax / 3 * max(120, dt + 60)


def _way(spots, road):
    """The steps from the first to the last of these spots, [path point, ...]. The spots between are single reports
    on the way: each lies on the road, or the road is made to go by it."""
    a, b, between = spots[0], spots[-1], spots[1:-1]
    d = track.dist(a, b)
    metres, line = (road(a, b) if 60 <= d <= FAR_M else None) or (None, None)
    if metres is not None and not road_fits(a, b, d, metres, far=True):
        metres = line = None
    line = [[a["lat"], a["lon"]], *json.loads(line or "[]"), [b["lat"], b["lon"]]]
    worst, k, at = 0.0, None, []
    for i, p in enumerate(between):
        off, along = _along(p, line, at[-1] if at else 0.0)
        at.append(min(along, track.line_metres(line)))
        off -= max(2 * _err(p) + ALONG_M, 0.35 * d if metres is None else 0.0)
        if off > worst:
            worst, k = off, i
    if k is not None:
        come, go, p = _way(spots[:k + 2], road), _way(spots[k + 1:], road), between[k]
        if not p.get("own_report"):
            _trim(p, come[-1], go[0])
        return come + go
    m, by = (metres, "road") if metres is not None else (d * (track.DETOUR if 60 < d <= FAR_M else 1.0), "line")
    out, long, done = [], track.line_metres(line), 0.0
    for p, along in zip(between + [b], at + [long]):            # its reports on the way, moved on to the road
        via, spot, rest = _cut(line, along - done) if p is not b else (line[1:-1], line[-1], [])
        out.append(dict(p, lat=spot[0], lon=spot[1], m=m * (along - done) / long if long else 0.0, by=by, via=via,
                        _from=a["ts_end"]))
        line, done = [spot, *rest, line[-1]], along
    return out


def own_path(seen, road):
    """The path of a tag that was by itself, from its reports."""
    spots = _places(seen)
    out, k = [dict(p, m=0.0, by=None, via=[]) for p in spots[:1]], 0
    while k + 1 < len(spots):
        j = k + 1
        while j + 1 < len(spots) and not spots[j]["sure"] and spots[j]["ts_end"] - spots[j]["ts"] < STOOD_S:
            j += 1                                  # only passing: on to the next place where it stood
        out += _way(spots[k:j + 1], road)
        k = j
    return out


# ---------------------------------------------------------------- on the bike: beside the GPS tracker
def _fixes(c, bike, t0, t1):
    """The tracker's fixes from t0 to t1, with the last one before and the first one after: [{ts, lat, lon, speed}]"""
    q = "SELECT ts, lat, lon, speed FROM points WHERE device_id=? AND lat IS NOT NULL AND (extra IS NULL OR extra NOT LIKE '%\"valid\":false%') AND "
    return [dict(r) for r in (c.execute(q + "ts<? ORDER BY ts DESC LIMIT 1", (bike, t0)).fetchall()
                              + c.execute(q + "ts>=? AND ts<=? ORDER BY ts", (bike, t0, t1)).fetchall()
                              + c.execute(q + "ts>? ORDER BY ts LIMIT 1", (bike, t1)).fetchall())]


def _beside(p, fixes, mate):
    """Was the tag with the GPS tracker when this report came in? Adds to it: `with` (None: nobody knows where the
    tracker was), `spot` (its fix then) and `last`, `next` (its fixes before and after that moment)."""
    times = [f["ts"] for f in fixes]
    i, j = bisect.bisect_left(times, p["ts"] - BEFORE_S), bisect.bisect_right(times, p["ts"] + AFTER_S)
    then, last, nxt = fixes[i:j], fixes[i - 1] if i else None, fixes[j] if j < len(fixes) else None
    near = 2 * _err(p) + MATE_M if mate else _err(p) + BESIDE_M
    ends = [f for f in (last, nxt) if f and track.dist(p, f) <= near]
    if then:
        line = [[f["lat"], f["lon"]] for f in fixes[max(0, i - 1):j + 1]]
        yes = (_along(p, line)[0] if len(line) > 1 else track.dist(p, then[0])) <= near
    else:                                           # it was silent then: it stood somewhere, or went there unseen
        known = last and (track.dist(last, nxt) <= STRAY_M if nxt else (last["speed"] or 0) < track.MOVE_KMH)
        yes = True if ends else False if known else None
    spot = min(then, key=lambda f: abs(f["ts"] - p["ts"])) if then else ends[0] if ends else last or nxt
    p.update({"with": yes, "spot": spot, "last": last, "next": nxt})


def _elsewhere(seen, newest):
    """When the backup tag was not on the bike: [(from, until)], both a spot of the tracker, None for an open end.
    Reports elsewhere that are too few to mean it are marked `wrong`. (`newest`: nothing came in after these.) While
    the tracker was silent and the tag was seen, the tag knows the way better, so that time counts here, too."""
    out, i = [], 0
    while i < len(seen):
        j = i
        while j < len(seen) and not seen[j]["with"]:
            j += 1
        run = seen[i:j]
        unknown = any(p["with"] is None for p in run)
        if run and (unknown or len(run) >= FAR_N and run[-1]["ts"] - run[0]["ts"] >= FAR_S or len(run) > 1 and j == len(seen) and newest):
            out.append((run[0]["last"] if run[0]["with"] is None else _at(seen[i - 1]) if i else None,
                        run[-1]["next"] if run[-1]["with"] is None else _at(seen[j]) if j < len(seen) else None))
        else:
            for p in run:
                p["wrong"] = True
        i = max(j, i + 1)
    return out


def _at(p):
    """The tracker's spot when this report came in."""
    return dict(p["spot"], ts=p["ts"])


def _always(seen):
    """Is this tag seen beside the tracker nearly always, and not only where the bike is parked at night?"""
    known = [p for p in seen if p["with"] is not None]
    near = [p for p in known if p["with"]]
    return len(known) >= ALWAYS_N and len(near) >= ALWAYS * len(known) \
        and max(track.dist(near[0]["spot"], p["spot"]) for p in near) >= ALWAYS_M


def _on_bike(seen, mate, newest, now):
    """When the tag was on the bike: [(from, until)], both a spot of the tracker."""
    out = []
    if not mate and not _always(seen):                                    # beside it here and beside it there: it came along,
        near = [i for i, p in enumerate(seen) if p["with"]]     # also when one phone in between was wrong
        for i, j in zip(near, near[1:]):
            p, q, other = seen[i], seen[j], seen[i + 1:j]
            if track.dist(p["spot"], q["spot"]) >= RODE_M and len(other) <= 1 and not any(x.get("own_report") for x in other):
                out.append((out.pop()[0] if out and out[-1][1]["ts"] == p["ts"] else _at(p), _at(q)))
        return out
    start = _at(seen[0]) if seen[0]["spot"] else None
    for a, z in _elsewhere(seen, newest):
        if start and a and a["ts"] >= start["ts"]:
            out.append((start, a))
        start = z
    if start and start["ts"] <= now:
        out.append((start, dict(_at(seen[-1]), ts=max(start["ts"], min(now, seen[-1]["ts"] + (KEEP_S if mate else 0))))))
    return out


def _spot(f):
    """A spot of the tracker as a place the tag was at."""
    return {"ts": f["ts"], "ts_end": f.get("ts_end") or f["ts"], "lat": f["lat"], "lon": f["lon"], "accuracy": 10.0,
            "own_report": 0, "seen": None, "sure": True, "m": 0.0, "by": None, "via": [], "left": f.get("left")}


def _part(ride, f, z, seen, stood):
    """The tracker's path from f to z, as the tag's own. `seen`: the reports of that time; `stood`: where the tracker was
    when the day began."""
    times = [p["ts"] for p in ride]
    i = max(0, bisect.bisect_right(times, f["ts"]) - 1)
    out = [dict(_spot(p), **{k: p.get(k) for k in ("speed", "m", "seen", "_lost")}, by=p.get("by") or "gps", bike=True, via=json.loads(p["via"] or "[]"))
           for p in ride[i:max(i + 1, bisect.bisect_right(times, z["ts"]))]]
    if not out:                                     # the tracker did not report that day: it stood where it was before
        return [dict(_spot(dict(stood or f, ts=f["ts"])), ts_end=max([f["ts"]] + [p["ts"] for p in seen]))]
    times = [p["ts"] for p in out]
    for p in (p for p in seen if p["ts"] >= times[0]):          # where it was seen on the way, or standing
        k = max(0, bisect.bisect_right(times, p["ts"]) - 1)
        if k + 1 < len(out) and p["ts"] > (out[k]["left"] or out[k]["ts_end"]) and times[k + 1] - p["ts"] < p["ts"] - times[k]:
            k += 1
        out[k]["seen"] = out[k]["seen"] or p["ts"]
    return out


# ---------------------------------------------------------------- the bike, where its tracker was silent
def _signs(c, bike, t0, t1):
    """What was heard of the tracker between two of its fixes: [(time, did the engine run)], the second None when it
    does not say. Positions without a real fix (no satellites) come every few seconds on the way only."""
    import gps
    out = []
    for r in c.execute("SELECT ts, extra FROM points WHERE device_id=? AND ts>? AND ts<? ORDER BY ts", (bike, t0, t1)):
        on = json.loads(r["extra"] or "{}").get("ignition")
        if on is None and out and r["ts"] - out[-1][0] <= track.SILENT_S:
            on, out[-1] = True, (out[-1][0], True)
        out.append((r["ts"], on))
    for r in c.execute("SELECT ts, text FROM tracker_replies WHERE device_id=? AND ts>? AND ts<?", (bike, t0, t1)):
        out.append((r["ts"], (gps.parse_status(r["text"]) or {}).get("acc")))
    return sorted(out, key=lambda x: x[0])


_kept = {}              # {(database, tracker, day): _quiet_for() of a day that is over}


def _quiet_for(c, bike, day):
    """The longest time without a word of this tracker, while the bike stood, that ended on this day (one of 86400 s). None
    when the day says nothing about its habits: nothing was heard of it, or not for nearly a day (it was off, or not used)."""
    a, z, tables = day * 86400, (day + 1) * 86400, ("points", "tracker_replies")
    rows = [(r["ts"], r if r["lat"] is not None else None) for r in c.execute("SELECT ts, lat, lon FROM points WHERE device_id=? AND ts>=? AND ts<?", (bike, a, z))]
    rows += [(r["ts"], None) for r in c.execute("SELECT ts FROM tracker_replies WHERE device_id=? AND ts>=? AND ts<?", (bike, a, z))]
    last = max((r[0] for t in tables for r in c.execute(f"SELECT MAX(ts) FROM {t} WHERE device_id=? AND ts<?", (bike, a)) if r[0]), default=None)
    here = c.execute("SELECT lat, lon FROM points WHERE device_id=? AND ts<? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1", (bike, a)).fetchone()
    long = 0
    for ts, p in sorted(rows, key=lambda x: x[0]):
        if last is None or ts - last > 72000:
            return None
        if not (p and here and track.dist(p, here) > MATE_M):
            long = max(long, ts - last)
        here, last = p or here, ts
    return long if rows else None


def _longest(c, bike, ts):
    """Silent for longer than this, a parked tracker is not asleep any more: it is off, or has no network. Some are heard all
    the time, others not before the next ride, and a setting changes that: what counts is its silence on two of three of the
    nine days nearest to unix time ts that tell, or more."""
    import db
    newest = max((r[0] or 0 for t in ("points", "tracker_replies") for r in c.execute(f"SELECT MAX(ts) FROM {t} WHERE device_id=?", (bike,)))) // 86400
    day, times = min(ts // 86400, newest), []
    for d in sorted(range(day - 14, min(day + 14, newest) + 1), key=lambda d: abs(d - day)):
        key = (db.DB_PATH, bike, d)
        if key not in _kept or d > newest - 2:
            if len(_kept) > 500:
                _kept.clear()
            _kept[key] = _quiet_for(c, bike, d)
        times += [] if _kept[key] is None else [_kept[key]]
        if len(times) == 9:
            break
    times.sort()
    try:
        t2 = int(json.loads(c.execute("SELECT config FROM devices WHERE id=?", (bike,)).fetchone()["config"] or "{}").get("t2") or 0)
    except (ValueError, TypeError, AttributeError):
        t2 = 0
    return max(track.QUIET_S, 2 * t2 + 300, 1.5 * times[len(times) // 3] if len(times) >= 3 else 0)


def _aboard(c, bike, tag, t0, limits):
    """Was the backup tag on the bike when its tracker fell silent? Not when phones had just seen it elsewhere again and again."""
    import db
    seen, run = reports(db.points_around(c, tag, t0, -LEAD), *limits[:2]), []
    fixes = _fixes(c, bike, seen[0]["ts"] - BEFORE_S, t0) if seen else []
    for p in reversed(seen):
        _beside(p, fixes, True)
        if p["with"]:
            break
        if p["with"] is False:
            run.append(p["ts"])
    return len(run) < FAR_N or run[0] - run[-1] < FAR_S


def _silent(ts, t0, t1, rode, signs, longest):
    """Was nothing heard of the tracker around this moment between its fixes at t0 and t1, for so long that only the tag
    knows where the bike was? Then when that began, else None. Parked and asleep a tracker is heard now and then, on
    the way all the time. `rode`: (at t0, until t1), is it known that it was on the way?"""
    on = rode[0]
    for s, engine in signs:
        if engine:
            on = True
        elif s <= ts:
            t0, on = s, False
        else:
            t1 = s
            break
    else:
        on = on or rode[1]
    return t0 if t1 - t0 > (track.RIDE_GAP_S if on else longest) else None


def _no_lonely(seen):
    """Without the reports that stand alone elsewhere, between two at one place: a phone that was wrong about its place is
    more likely than a trip there and back that nobody else saw."""
    out = []
    for p, q in zip(seen, seen[1:] + [None]):
        if not (out and q and not p["sure"] and not p.get("own_report") and _same(out[-1], q) and not _same(out[-1], p) and not _same(p, q)):
            out.append(p)
    return out


def _told(c, bike, tag, f, z, t0, t1, line, day, limits, road):
    """The bike's way from spot f of its tracker, heard there until t0, to spot z, heard there from t1 on (None: not heard
    since), as the backup tag tells it: [f, ..., z] like own_path(), or None when it says nothing new. `line`: where the
    tracker was in the minutes before t0."""
    vmax, most, longest = limits
    import db
    lo, hi = max(t0, day[0]), min(t1, day[1] - 1)
    seen = [p for p in reports(db.points_around(c, tag, lo, -LEAD) + db.get_points(c, tag, lo, hi) + db.points_around(c, tag, hi + 1, TAIL), vmax, most)
            if t0 < p["ts"] < t1]
    signs, stood, keep, run, news = None, t0, [], [], False
    apart = bool(z) and track.dist(f, z) >= STRAY_M
    rode = (bool(f.get("_rode")) and f["ts_end"] - f["ts"] <= 30, apart)
    here = f                                        # where it was known to be before this run of reports elsewhere

    def enough(there):
        """The reports of this run are the bike: one is enough when it is known to have gone somewhere, or from the owner's
        own phone; for a ride there and back it takes more, because now and then a phone is wrong about its place."""
        return any(p.get("own_report") for p in run) or len(run) >= FAR_N \
            or len(run) > 1 and run[-1]["ts"] - run[0]["ts"] >= FAR_S and _same(run[0], run[-1]) \
            or bool(run) and (rode[0] and stood == t0 or bool(there) and there is not here and apart)
    for p in seen:
        near = 2 * _err(p) + MATE_M
        at = f if track.dist(p, f) <= near else z if z and track.dist(p, z) <= near else None
        if at is None and p["ts"] - t0 <= BEFORE_S and len(line) > 1 and _along(p, line)[0] <= near:
            continue                                # the phone's own position was some minutes old
        if at is None or at is not here:
            if signs is None:
                if not _aboard(c, bike, tag, t0, limits):
                    return None
                signs = _signs(c, bike, t0, t1)
            since = _silent(p["ts"], t0, t1, rode, signs, longest)
            if since is None or not _reach(dict(f, ts=since), p, vmax) or z and not _reach(p, z, vmax):
                continue                            # the tracker knew better then: the tag was off the bike, or this report is wrong
            if not news and not run:
                stood = since
        if at is None:
            run.append(p)
            continue
        ok = enough(at)
        if ok or at is not here:
            keep, news = keep + (run if ok else []), True
        run, here = [], at
        keep.append(p)
    if enough(z):
        keep, news = keep + run, True
    if not news:
        return None
    return own_path(_no_lonely([_spot(dict(f, ts=stood))] + keep + ([_spot(z)] if z else [])), road)


def fill(c, bike, tag, path, a, b, road):
    """The tracker's path (from before the day [a, b) until after it) with the way of the backup tag where the tracker was
    silent: no power, no network, no satellites. That tag is hidden on the bike, so where phones saw it the bike was.
    The steps it tells have `by`, like those of a tag."""
    import db
    now, limits, out = int(time.time()), None, []
    for k, p in enumerate(path):
        out.append(p)
        nxt = path[k + 1] if k + 1 < len(path) else None
        for t0, t1 in p.pop("_quiet", []) + [(None, nxt["ts"] if nxt else now)]:     # silent while it stood there, or gone from there
            f, same = out[-1], t0 is not None
            t0 = t0 or f["ts_end"]
            if t1 - t0 <= track.RIDE_GAP_S or t1 < a or t0 >= b:
                continue
            limits = limits or (db.setting_float(c, "path_max_speed_kmh"), db.setting_float(c, "path_max_accuracy_m"), _longest(c, bike, a))
            line = [[q["lat"], q["lon"]] for q in out[-40:] if q["ts_end"] >= t0 - BEFORE_S]
            z = dict(f, ts=t1) if same else nxt
            way = _told(c, bike, tag, dict(f, ts_end=t0), z, t0, t1, line, (a, b), limits, road)
            if not way or len(way) < 2:
                continue
            f["ts_end"] = way[0]["ts_end"]
            for q in way[1:]:
                new = dict(q, tag=True, gap_before=True, via=json.dumps(q["via"], separators=(",", ":")) if q["via"] else None, left=None, _lost=False)
                if z and q is way[-1]:
                    z.update({x: new[x] for x in ("m", "by", "via", "seen", "gap_before")}, ts=min(z["ts"], new["ts"]))
                    new = z
                track.leave(out[-1], new)
                if out[-1] is not f:                # seen there in passing: it went on soon, and stood somewhere else
                    out[-1]["_lost"] = out[-1]["ts_end"] - out[-1]["ts"] < STOOD_S
                if new is not nxt:
                    out.append(new)
    return out


def silences(c, bike, a, b, told):
    """When nothing was heard of the bike's tracker between a and b, for so long that it can have gone anywhere:
    [(from, until), ...]. The same rule as _silent(), for every sign of life at once. A tracker that is never heard while the
    bike stands says nothing by it, unless the tag `told` of a way."""
    import gps
    one = lambda q, t: [r["ts"] for table in ("points", "tracker_replies") for r in c.execute(q.format(table), (bike, t))]
    lo = max(one("SELECT ts FROM {} WHERE device_id=? AND ts<=? ORDER BY ts DESC LIMIT 1", a), default=a)
    hi = min(one("SELECT ts FROM {} WHERE device_id=? AND ts>=? ORDER BY ts LIMIT 1", b), default=b)
    signs = [(r["ts"], {"lat": r["lat"], "lon": r["lon"]} if r["lat"] is not None else None,
              (r["speed"] or 0) >= track.MOVE_KMH or bool(json.loads(r["extra"] or "{}").get("ignition")))
             for r in c.execute("SELECT ts, lat, lon, speed, extra FROM points WHERE device_id=? AND ts BETWEEN ? AND ?", (bike, lo, hi))]
    signs += [(r["ts"], None, bool((gps.parse_status(r["text"]) or {}).get("acc")))
              for r in c.execute("SELECT ts, text FROM tracker_replies WHERE device_id=? AND ts BETWEEN ? AND ?", (bike, lo, hi))]
    signs.sort(key=lambda x: x[0])
    then, out, longest = None, [], _longest(c, bike, a)
    if longest > ASLEEP_S and not told:
        longest = math.inf
    for (t1, spot, _), (t0, before, rode) in zip(([(hi, None, False)] + signs[::-1]), signs[::-1]):      # from the last to the first
        then = spot or then                         # where it was heard next, and where before this
        here = before or next((x for t, x, _ in reversed(signs) if x and t < t0), None)
        if t1 - t0 > (track.RIDE_GAP_S if rode or then and here and track.dist(then, here) >= STRAY_M else longest):
            out.insert(0, (max(t0, a), min(t1, b)))
    return [(x, y) for x, y in out if y > x]


def unsure(c, bike, tag, path, a, b):
    """How much of the bike's path on this day, or from a to b of it, is an estimate because its tracker was silent: (km, hours
    of silence between 6 AM and midnight, km that it may be off by). `tag`: the backup tag of that day, or None."""
    dark = silences(c, bike, a, min(b, int(time.time())), any(p.get("by") for p in path))
    if not dark:
        return 0.0, 0.0, 0.0
    day, woke = datetime.date.fromtimestamp(a), lambda x, y: max(0, y - max(x, track.midnight(day) + 6 * 3600)) / 3600
    km = sum(p["m"] for q, p in zip(path, path[1:]) if p.get("by") or p["gap_before"] and any(x < p["ts"] and q["ts_end"] < y for x, y in dark)) / 1000
    hours = blind = 0.0
    for x, y in dark:
        seen = [r["ts"] for r in c.execute("SELECT ts FROM points WHERE device_id=? AND ts BETWEEN ? AND ? AND lat IS NOT NULL ORDER BY ts",
                                           (tag, x - SEES_S, y + SEES_S))]
        hours += woke(x, y)
        blind += sum(woke(max(x, p + SEES_S), min(y, q - SEES_S)) for p, q in zip([x - SEES_S] + seen, seen + [y + SEES_S]) if q - p > 2 * SEES_S)
    return km, hours, math.sqrt((TOLD_PART * km) ** 2 + (UNSEEN_KM * hours / DAY_H) ** 2 + (BLIND_KM * blind / DAY_H) ** 2)


def _told_by_it(c, bike, tag, seen, ride, a, b, now, limits):
    """The same seen from the tag: where its reports told the bike's way (`ride`, of this day), it was on the bike."""
    times, longest, there = [q["ts"] for q in ride], None, {}
    for p in (p for p in seen if not p["with"]):
        if a <= p["ts"] < b:
            k = bisect.bisect_right(times, p["ts"])
            spots = ride[max(0, k - 1):k + 1]
            if any(q.get("by") for q in spots):
                p["with"], p["wrong"] = True, min(track.dist(p, q) for q in spots) > 2 * _err(p) + MATE_M
        else:
            fix = _fixes(c, bike, p["ts"], p["ts"])
            last, nxt = next((f for f in reversed(fix) if f["ts"] <= p["ts"]), None), next((f for f in fix if f["ts"] > p["ts"]), None)
            if last:
                longest, t0, t1 = longest or _longest(c, bike, a), last["ts"], nxt["ts"] if nxt else now
                rode = ((last["speed"] or 0) >= track.MOVE_KMH, bool(nxt) and track.dist(last, nxt) >= STRAY_M)
                if _silent(p["ts"], t0, t1, rode, _signs(c, bike, t0, t1), longest) is not None:
                    there[t0] = there[t0] if t0 in there else _aboard(c, bike, tag, t0, limits)
                    p["with"] = there[t0]


# ---------------------------------------------------------------- one day
def day_path(c, tag, a, b, s, ridden, road):
    """The path of one local day [a, b), like track._day_path(): it starts where the tag was at midnight, and a step
    belongs to the day in which it ends. ridden(): the GPS tracker's path of that day."""
    import db
    import garage
    vmax, most, gap = (db.setting_float(c, k) for k in ("path_max_speed_kmh", "path_max_accuracy_m", "path_gap_minutes"))
    after = db.points_around(c, tag, b, TAIL)
    seen = reports(db.points_around(c, tag, a, -LEAD) + db.get_points(c, tag, a, b - 1) + after, vmax, most)
    bike, now, along = garage.gps_device(c), int(time.time()), []
    if seen and bike:
        mate, today = track.mates(s)(datetime.date.fromtimestamp(a)) == tag, [p["ts"] for p in seen if a <= p["ts"] < b]
        fixes = _fixes(c, bike, today[0] - BEFORE_S, today[-1] + AFTER_S) if today else []
        for p in seen:
            _beside(p, fixes if a <= p["ts"] < b else _fixes(c, bike, p["ts"] - BEFORE_S, p["ts"] + AFTER_S), mate)
        if mate:
            _told_by_it(c, bike, tag, seen, ridden(), a, b, now, (vmax, most))
        along = _on_bike(seen, mate, len(after) < TAIL, now)
    ride = ridden() if any(f["ts"] < b and z["ts"] >= a for f, z in along) else []
    stood = next((f for f in _fixes(c, bike, a, a) if f["ts"] <= a), None) if along and not ride else None
    out, left = [], [p for p in seen if not p.get("wrong")]

    def alone(until, to=None):
        """By itself until then, and on to the spot where it got on the bike."""
        run = [p for p in left if p["ts"] < until]
        way = own_path(out[-1:] + run + ([to] if to else []), road)
        if out and way:                             # it was still where it got off
            out[-1].update(ts_end=max(out[-1]["ts_end"], way[0]["ts_end"]), seen=out[-1]["seen"] or way[0]["seen"])
            way = way[1:]
        out.extend(way)

    for f, z in along:
        if z["ts"] < a:                             # before this day: only where it ended counts
            out = [_spot(z)]
        elif f["ts"] < b:
            part = _part(ride, f, z, [p for p in left if f["ts"] <= p["ts"] <= z["ts"] and p["with"]], stood)
            if f["ts"] < a:
                out = part
            else:
                alone(f["ts"], part[0])
                out[-1].update(ts_end=max(out[-1]["ts_end"], part[0]["ts_end"]), left=part[0]["left"], seen=out[-1]["seen"] or part[0]["seen"])
                out += part[1:]
        else:
            alone(f["ts"], _spot(f))
            left = []
            break
        left = [p for p in left if p["ts"] > z["ts"]]
    alone(math.inf)
    return _day(out, a, b, gap * 60)


def _day(path, a, b, gap_s):
    """The points of the day [a, b), the first one where it was at midnight, with all that track.gps_path() gives."""
    for q, p in zip([None] + path, path):
        p["gap_before"] = bool(q) and p["by"] != "gps" and p["ts"] - q["ts_end"] > gap_s
        if p["by"] != "gps" and p.get("left") is None:
            p["left"] = p["ts_end"]
    came = next((p for p in reversed(path) if p["ts"] < a), None)
    out = [p for p in path if a <= p["ts"] < b]
    if came and not (out and out[0]["ts"] == a):
        out.insert(0, dict(came, ts=a, ts_end=max(a, came["ts_end"]), left=max(a, came["left"] or a), m=0.0, gap_before=False))
        out[0]["seen"] = None
    if came or path and path[0]["ts"] == a:
        out[0]["came"] = True
    keys = ("ts", "ts_end", "left", "lat", "lon", "m", "by", "bike", "seen", "gap_before", "speed", "accuracy", "own_report", "came")
    return [dict({k: p[k] for k in keys if k in p}, via=json.dumps(p["via"], separators=(",", ":")) if p["via"] else None,
                 ts_end=min(p["ts_end"], b), left=None if p["left"] is None else min(p["left"], b), _lost=bool(p.get("_lost"))) for p in out]
