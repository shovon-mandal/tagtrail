"""
Made-up data for the pictures in the user guide. Nothing here is real: the bike, the
routes, every refuel, every cost and every paper number are samples. The guide is public
(the repo is), so never take its pictures from the owner's own database.

    TAGTRAIL_DB=/tmp/guide/demo.db python3 docs/manual/demo.py      (build.sh does this)
"""
import datetime
import json
import math
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
if not os.environ.get("TAGTRAIL_DB"):
    sys.exit("Set TAGTRAIL_DB to a throwaway file first: this script fills it with sample data.")
if __name__ == "__main__" and os.path.exists(os.environ["TAGTRAIL_DB"]):
    sys.exit("That database already exists. Give the path of a new one.")

import db          # noqa: E402
import demo_data   # noqa: E402
import garage      # noqa: E402
import roads       # noqa: E402
import routing     # noqa: E402

BIKE = "gps:350000000000017"           # not a real IMEI
ROUTES = json.load(open(os.path.join(HERE, "routes.json"), encoding="utf-8"))   # also drawn on the sample map
NOW = int(time.time())
DAYS = 45
PRICE = 125                            # Tk per litre, sample
R = random.Random(11)


def metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320, (a[1] - b[1]) * 111320 * math.cos(math.radians(a[0])))


def ride(route, start, back=False, dead=None):
    """One ride as the tracker would report it: a point every 10 s a few metres beside the road, speeding up and
    slowing down. dead: the part of the road where it finds no network, (.35, .75) of its length say."""
    line = ROUTES[route][::-1] if back else ROUTES[route]
    total = sum(metres(a, b) for a, b in zip(line, line[1:]))
    out, done, t, v = [], 0.0, start, 0.0
    while done < total:
        left, x = total - done, done
        for a, b in zip(line, line[1:]):
            d = metres(a, b)
            if x <= d:
                break
            x -= d
        f = x / d
        if not dead or not dead[0] < (1 - done / total if back else done / total) < dead[1]:
            out.append(point(t, a[0] + (b[0] - a[0]) * f + R.gauss(0, 2e-5), a[1] + (b[1] - a[1]) * f + R.gauss(0, 2e-5), v,
                             math.degrees(math.atan2((b[1] - a[1]) * math.cos(math.radians(a[0])), b[0] - a[0])) % 360))
        v = min(v + 9, R.uniform(28, 44), 10 + left / 12)
        done += max(v, 8) / 3.6 * 10
        t += 10
    out.append(point(t, *line[-1], 0, 0))
    out.append(point(t + 30, *line[-1], 0, 0, False))
    return out, t + 30


def sample_road(profile, way, bearings=None):
    """The road between two spots, as the road service would answer: along the sample routes."""
    legs = []
    for a, b in zip(way, way[1:]):
        at = lambda p, line: min(range(len(line)), key=lambda i: metres(line[i], (p["lat"], p["lon"])))
        off = lambda line: metres(line[at(a, line)], (a["lat"], a["lon"])) + metres(line[at(b, line)], (b["lat"], b["lon"]))
        line = min((fine(r) for r in ROUTES.values()), key=off)
        i, j = at(a, line), at(b, line)
        legs.append({"coords": [list(p) for p in (line[i:j + 1] if i <= j else line[j:i + 1][::-1])], "snap_a": 5, "snap_b": 5})
    return legs


def fine(line, every=25):
    """The same line with a corner at least every 25 m."""
    out = [tuple(line[0])]
    for a, b in zip(line, line[1:]):
        n = max(1, round(metres(a, b) / every))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(1, n + 1)]
    return out


def point(t, lat, lon, speed, course, on=True):
    return {"ts": int(t), "lat": lat, "lon": lon, "accuracy": 8.0, "own_report": 0, "speed": round(speed, 1), "course": round(course),
            "extra": {"power": 13.9 if on else 12.6, "battery": 96, "ignition": on, "motion": speed > 2, "sat": 11, "rssi": 4, "valid": True}}


def bike(c):
    today = datetime.date.fromtimestamp(NOW)
    pts = []
    for back in range(DAYS, -1, -1):
        day = today - datetime.timedelta(days=back)
        at = lambda h: datetime.datetime.combine(day, datetime.time()).timestamp() + h * 3600 + R.randint(-600, 600)
        plan, weekday = [], (3 - back) % 7                      # counted back from today, so the pictures are the same on any day
        if weekday != 4:                                        # the day off
            plan = [("home-office", at(8.7), False), ("home-office", at(16.6), True)]
            if weekday in (0, 2):
                plan = [("home-office", at(8.7), False), ("office-kuet", at(13), False), ("home-kuet", at(16.8), True)]
        if weekday in (3, 4, 5):
            plan.append(("home-market", at(17.7), False))
            plan.append(("home-market", at(18.3), True))
        for route, start, rev in plan:
            if start > NOW - 1500:
                continue
            got, end = ride(route, start, rev, (.33, .77) if route == "home-office" and back % 4 == 0 else None)
            pts += got
    last, at, parked = pts[-1], NOW - 12 * 86400, []
    for p, nxt in zip(pts, pts[1:] + [{"ts": NOW - 60}]):
        if p["ts"] > at and nxt["ts"] - p["ts"] > 1200:         # parked: a quiet report now and then
            parked += [point(t, p["lat"], p["lon"], 0, 0, False) for t in range(p["ts"] + 600, nxt["ts"] - 300, 1800)]
    pts = sorted(pts + parked, key=lambda p: p["ts"]) + [point(NOW - 40, last["lat"], last["lon"], 0, 0, False)]
    db.upsert_device(c, BIKE, "My bike", source="gps", icon="motorbike")
    db.insert_points(c, BIKE, pts)
    c.execute("UPDATE devices SET created_at=?, gps_status='online', gps_heard=?, phone='01700000000', last_check=?, last_result='ok 1 1' WHERE id=?",
              (NOW - 90 * 86400, NOW - 40, NOW - 20, BIKE))
    import gps
    gps.record_reply(c, BIKE, NOW - 60, "Charging:12.6V; ACC:OFF; GPRS:Link Up; GPS:FIXED, SVS Used in fix:11; NW Signal Level:Strong; Defense:ON; PWRMD:1;")
    gps.record_reply(c, BIKE, NOW - 3600, "DEMO_GT06_v01; IMEI:350000000000017; IP:demo.traccar.org Port:5023; Apn:internet; timezone:E,6,0; T1:10; T2:300; PWRMD:1;")


def log(c):
    """A year of sample costs. Round numbers on purpose, so nobody takes them for real ones."""
    today = datetime.date.fromtimestamp(NOW)
    ago = lambda n: today - datetime.timedelta(days=n)
    add = lambda n, cats, cost, odo, **kw: garage.add_entry(c, {"date": ago(n).isoformat(), "cats": cats, "cost": cost, "odo": odo, **kw})
    odo = 10000
    for i in range(12, 0, -1):
        n = i * 30 - 21
        litres = (12.0, 11.5, 12.5)[i % 3]
        add(n, ["Fuel"], litres * PRICE, odo, litres=litres, rate=PRICE, full=True, note="Sample pump")
        if i % 4 == 0:
            add(n - 2, ["Engine Oil"], 600, odo + 40, note="Sample oil change")
        if i % 3 == 1:
            add(n - 3, ["Servicing", "Wash"], 500, odo + 60, note="Sample service",
                next_date=(ago(n - 3) + datetime.timedelta(days=90)).isoformat())
        if i in (5, 9):
            add(n - 6, ["Parts"], 1000, odo + 90, note="Sample part: brake pads")
        odo += (500, 480, 520)[i % 3]
    for kind, title, num, left, det in (
            ("Tax token", "Tax token", "TT-SAMPLE-0001", 120, {"Paid at": "Sample bank"}),
            ("Registration", "Registration", "SAMPLE METRO-LA-00-0000", None, {"Chassis no.": "SAMPLE-CHASSIS-001", "Engine no.": "SAMPLE-ENGINE-001"}),
            ("Driving licence", "Driving licence", "DL-SAMPLE-0001", 900, {"Name": "Sample Owner"})):
        garage.save_doc(c, {"kind": kind, "title": title, "number": num, "details": det,
                            "issue": ago(200).isoformat(), "expiry": (today + datetime.timedelta(days=left)).isoformat() if left else ""})
    garage.save_doc(c, {"kind": "JoyRide card", "title": "JoyRide card 1", "number": "CARD-SAMPLE-01", "issue": ago(150).isoformat(),
                        "expiry": (today + datetime.timedelta(days=215)).isoformat(), "details": {"Card number": "CARD-SAMPLE-01", "Services included": "10"}})


def on_the_bike(c, days=10):
    """What is seen of a tag on the bike: now and then a phone passes it, and says where that phone was."""
    out, due, rode, last = [], 0, None, None

    def seen(t, p):
        out.append({"ts": t, "lat": p["lat"] + R.gauss(0, 1e-4), "lon": p["lon"] + R.gauss(0, 1e-4),
                    "accuracy": R.choice([12, 18, 30, 45]), "own_report": int(R.random() < .3)})
    for p in c.execute("SELECT ts, lat, lon, speed FROM points WHERE device_id=? AND lat IS NOT NULL AND ts BETWEEN ? AND ? ORDER BY ts",
                       (BIKE, NOW - days * 86400, NOW - 120)):
        while last and last["ts"] < due < p["ts"] - 120:                # parked, and the tracker asleep
            seen(due, last)
            due += R.randint(1800, 5400)
        if (p["speed"] > 2) != rode:
            due, rode = min(due, p["ts"] + R.randint(60, 400)), p["speed"] > 2
        if p["ts"] >= due:
            seen(p["ts"] + 3, p)
            due = p["ts"] + (R.randint(150, 600) if p["speed"] > 2 else R.randint(1800, 5400))
        last = p
    return out


SILENT = 9                             # so many days ago, before the first reading of the meter: it stays an estimate


def silent(c):
    """That day the tracker lost its power at noon, until the next morning. Only the tag on the bike was seen."""
    day = datetime.datetime.combine(datetime.date.fromtimestamp(NOW) - datetime.timedelta(days=SILENT), datetime.time()).timestamp()
    c.execute("DELETE FROM points WHERE device_id=? AND ts BETWEEN ? AND ?", (BIKE, day + 12.5 * 3600, day + 31 * 3600))


def readings(c):
    """The meter typed on the last five evenings. It counts 3 % more than the road, as many meters do."""
    evening = lambda back: int(datetime.datetime.combine(datetime.date.fromtimestamp(NOW) - datetime.timedelta(days=back), datetime.time(21)).timestamp())
    km, now = (lambda t: garage._km_since(c, BIKE, t)[0]), garage.odometer(c)["now"]
    for back in (5, 4, 3, 2, 1):
        garage.add_entry(c, {"date": datetime.date.fromtimestamp(evening(back)).isoformat(), "at": evening(back), "cats": ["Odometer"], "meter": True,
                             "note": "Meter reading", "odo": int(now - km(evening(5)) + 1.03 * (km(evening(5)) - km(evening(back))))})


def main():
    db.init()
    random.seed(7)
    with db.session() as c:
        bike(c)
        for name, (lat, lon, r) in demo_data.PLACES.items():
            db.add_place(c, "University" if name == "KUET" else name, lat, lon, r, alert=1 if name in ("Home", "Office") else 0)
        today0 = datetime.datetime.combine(datetime.date.fromtimestamp(NOW), datetime.time()).timestamp()
        for tag, name, who, icon in (("demo-keys", "Bike tag", None, "key"), ("demo-bag", "Office bag", "demo-bag", "bag")):
            db.upsert_device(c, tag, name)
            db.update_device(c, tag, icon=icon)
            pts = [] if who else on_the_bike(c)
            for d in range(10, -1, -1) if who else ():
                demo_data.day_plan(pts, today0 - d * 86400, who)
            db.insert_points(c, tag, [p for p in pts if p["ts"] <= NOW - 120])
            db.set_device_check(c, tag, "", "ok 4 1")
        silent(c)
        db.upsert_device(c, "demo-handbag", "Handbag", account="sample")
        db.update_device(c, "demo-handbag", hidden=True)               # only for the Google accounts picture
        db.insert_points(c, "demo-handbag", [{"ts": NOW - 1500, "lat": 22.8178, "lon": 89.5512, "accuracy": 20}])
        db.set_device_check(c, "demo-handbag", "", "ok 1 1")
        c.execute("INSERT INTO accounts(id, email, label, added, last_run) VALUES ('sample', 'family@gmail.com', 'Family', ?, ?)", (NOW - 86400, NOW - 30))
        log(c)
        db.set_settings(c, {"default_device": BIKE, "backup_tag": "demo-keys", "traccar_enabled": "1", "traccar_user": "you@example.com", "traccar_pass": "sample",
                            "public_url": "https://tagtrail.example.com", "notify_url": "http://127.0.0.1:2586/sample", "notify_token": "sample", "notify_public": "https://tagtrail.example.com/sample", "notify_url2": "https://ntfy.sh/sample",
                            "bike_facts": json.dumps({"reg": "SAMPLE METRO-LA-00-0000", "chassis": "SAMPLE-CHASSIS-001", "engine": "SAMPLE-ENGINE-001",
                                                      "model": "Sample 125, black", "owner": "Sample Owner", "phone": "01700-000000"})})
        for t, dev, ev, msg in ((3600 * 3, BIKE, "ignition", "My bike: engine started at Home"), (3600 * 26, BIKE, "watch", "My bike moved while parked near Office")):
            c.execute("INSERT INTO alerts(device_id, event, ts, message, seen, pushed, lat, lon) VALUES (?,?,?,?,1,1,22.8178,89.5512)", (dev, ev, NOW - t, msg))
        db.set_status(c, last_run=NOW, alive=NOW, last_new=2, last_error="", mode="", gps_last_run=NOW, gps_devices=1, started=NOW - 86400 * 6, backup_at=NOW - 3600 * 8, conn_checked=NOW,
                      gdrive_at=NOW - 3600 * 8, gdrive_account="you@gmail.com", gdrive_mb="3.2", gdrive_used="96", gdrive_days=30, gdrive_every=1)
        db.set_settings(c, {"gdrive_client_id": "sample.apps.googleusercontent.com", "gdrive_token": "sample"})
    routing._osrm = sample_road
    while roads.work() <= 20:                                           # the roads of the stretches without network, day by day
        pass
    with db.session() as c:
        readings(c)
    print("sample database ready")


if __name__ == "__main__":
    main()
