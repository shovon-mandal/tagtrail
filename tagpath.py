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
FAR_M = 150000          # farther than this no road is looked for: it flew, or was off for days
LEAD, TAIL = 12, 4      # reports read before and after a day: where it was at midnight, and whether it rode along

BESIDE_M = 80           # this close to the tracker, and its own error, it was with it ...
MATE_M = 150            # ... the tag that is hidden on the bike: this close, and twice its own error
BEFORE_S, AFTER_S = 300, 120    # a phone's own position may be some minutes old when it reports a tag
RODE_M = 150            # the tracker went this far between two reports beside it: the tag came along
FAR_N, FAR_S = 3, 600   # the backup tag was off the bike when it was seen elsewhere so often, over so long
KEEP_S = 86400          # the backup tag was not seen since: it counts as on the bike for so long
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


def road_fits(a, b, d, road_m, vmax=120):
    """Can the tag have come from a to b, d metres apart in a straight line, along this road? (Both ends may be
    off, so the road can be a little shorter than that line.)"""
    return d - 2 * (_err(a) + _err(b)) <= road_m <= 2 * d + 300 and road_m <= vmax / 3 * max(120, b["ts"] - a["ts_end"] + 60)


def _way(spots, road):
    """The steps from the first to the last of these spots, [path point, ...]. The spots between are single reports
    on the way: each lies on the road, or the road is made to go by it."""
    a, b, between = spots[0], spots[-1], spots[1:-1]
    d = track.dist(a, b)
    metres, line = (road(a, b) if 60 <= d <= FAR_M else None) or (None, None)
    if metres is not None and not road_fits(a, b, d, metres):
        metres = line = None
    line = [[a["lat"], a["lon"]], *json.loads(line or "[]"), [b["lat"], b["lon"]]]
    worst, k, at = 0.0, None, []
    for i, p in enumerate(between):
        off, along = _along(p, line, at[-1] if at else 0.0)
        at.append(along)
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


def _part(ride, f, z, seen):
    """The tracker's path from f to z, as the tag's own. `seen`: the reports of that time."""
    times = [p["ts"] for p in ride]
    i = max(0, bisect.bisect_right(times, f["ts"]) - 1)
    out = [dict(_spot(p), speed=p.get("speed"), m=p["m"], by="gps", via=json.loads(p["via"] or "[]"))
           for p in ride[i:max(i + 1, bisect.bisect_right(times, z["ts"]))]]
    if not out:                                     # the tracker did not report that day: it stood where it was before
        return [dict(_spot(dict(seen[-1]["spot"], ts=f["ts"]) if seen else f), ts_end=max([f["ts"]] + [p["ts"] for p in seen]))]
    times = [p["ts"] for p in out]
    for p in (p for p in seen if p["ts"] >= times[0]):          # where it was seen on the way, or standing
        k = max(0, bisect.bisect_right(times, p["ts"]) - 1)
        if k + 1 < len(out) and p["ts"] > (out[k]["left"] or out[k]["ts_end"]) and times[k + 1] - p["ts"] < p["ts"] - times[k]:
            k += 1
        out[k]["seen"] = out[k]["seen"] or p["ts"]
    return out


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
        mate, today = s.get("backup_tag") == tag, [p["ts"] for p in seen if a <= p["ts"] < b]
        fixes = _fixes(c, bike, today[0] - BEFORE_S, today[-1] + AFTER_S) if today else []
        for p in seen:
            _beside(p, fixes if a <= p["ts"] < b else _fixes(c, bike, p["ts"] - BEFORE_S, p["ts"] + AFTER_S), mate)
        along = _on_bike(seen, mate, len(after) < TAIL, now)
    ride = ridden() if any(f["ts"] < b and z["ts"] >= a for f, z in along) else []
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
            part = _part(ride, f, z, [p for p in left if f["ts"] <= p["ts"] <= z["ts"] and p["with"]])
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
    keys = ("ts", "ts_end", "left", "lat", "lon", "m", "by", "seen", "gap_before", "speed", "accuracy", "own_report", "came")
    return [dict({k: p[k] for k in keys if k in p}, via=json.dumps(p["via"], separators=(",", ":")) if p["via"] else None,
                 ts_end=min(p["ts_end"], b), left=None if p["left"] is None else min(p["left"], b), _lost=False) for p in out]
