"""
TagTrail - fill the database with fake Khulna movement so the UI can be tried
without a real tag.

    python demo_data.py          # 7 days, 2 demo tags, sample places
    python demo_data.py --clear  # remove demo data only
"""
import argparse
import math
import random
import time

import db
import events

PLACES = {
    "Home":       (22.8178, 89.5512, 120),
    "Office":     (22.8127, 89.5638, 150),
    "KUET":       (22.8995, 89.5022, 300),
    "New Market": (22.8219, 89.5583, 120),
    "Rupsha":     (22.8046, 89.5795, 150),
}
DEMO_DEVICES = [("demo-bag", "Office bag"), ("demo-bike", "Bike keys")]


def jitter(lat, lon, metres):
    r = metres * math.sqrt(random.random())
    a = random.random() * 2 * math.pi
    return lat + (r * math.cos(a)) / 111320, lon + (r * math.sin(a)) / (111320 * math.cos(math.radians(lat)))


def stay(out, place, start, end, gap=(15, 45), own=0.25):
    lat, lon, _ = PLACES[place]
    t = start
    while t < end:
        if random.random() > 0.2:  # sometimes no phone nearby -> no report
            la, lo = jitter(lat, lon, 25)
            out.append({"ts": int(t), "lat": la, "lon": lo, "accuracy": random.choice([10, 20, 35, 50]),
                        "own_report": random.random() < own})
        t += random.randint(*gap) * 60
    return end


def travel(out, a, b, start, minutes):
    (la1, lo1, _), (la2, lo2, _) = PLACES[a], PLACES[b]
    # bend the road a little so the path is not a perfect straight line
    mid_lat = (la1 + la2) / 2 + random.uniform(-0.004, 0.004)
    mid_lon = (lo1 + lo2) / 2 + random.uniform(-0.004, 0.004)
    t = start
    steps = max(2, minutes // 4)
    for i in range(1, steps):
        f = i / steps
        lat = (1 - f) ** 2 * la1 + 2 * (1 - f) * f * mid_lat + f ** 2 * la2
        lon = (1 - f) ** 2 * lo1 + 2 * (1 - f) * f * mid_lon + f ** 2 * lo2
        t = start + f * minutes * 60
        if random.random() > 0.35:
            la, lo = jitter(lat, lon, 15)
            out.append({"ts": int(t), "lat": la, "lon": lo, "accuracy": 30, "own_report": False})
    return start + minutes * 60


def day_plan(out, day0, who):
    h = lambda x: day0 + x * 3600
    if who == "demo-bag":
        t = stay(out, "Home", h(0), h(8.7 + random.uniform(0, 0.5)), gap=(30, 70))
        t = travel(out, "Home", "Office", t, random.randint(18, 28))
        t = stay(out, "Office", t, h(15.5 + random.uniform(0, 1)), gap=(10, 30), own=0.1)
        if random.random() < 0.5:
            t = travel(out, "Office", "KUET", t, random.randint(35, 50))
            t = stay(out, "KUET", t, t + random.randint(60, 120) * 60, gap=(8, 20), own=0)
            t = travel(out, "KUET", "Home", t, random.randint(35, 50))
        else:
            t = travel(out, "Office", "New Market", t, 12)
            t = stay(out, "New Market", t, t + random.randint(25, 60) * 60, gap=(5, 12), own=0)
            t = travel(out, "New Market", "Home", t, 10)
        stay(out, "Home", t, h(24), gap=(30, 70))
    else:
        t = stay(out, "Home", h(0), h(10 + random.uniform(0, 2)), gap=(30, 80))
        t = travel(out, "Home", "Rupsha", t, random.randint(15, 22))
        t = stay(out, "Rupsha", t, t + random.randint(40, 90) * 60, gap=(8, 20), own=0)
        t = travel(out, "Rupsha", "New Market", t, 16)
        t = stay(out, "New Market", t, t + random.randint(20, 50) * 60, gap=(6, 15), own=0)
        t = travel(out, "New Market", "Home", t, 10)
        stay(out, "Home", t, h(24), gap=(30, 80))


def clear(c):
    for dev_id, _ in DEMO_DEVICES:
        c.execute("DELETE FROM points WHERE device_id=?", (dev_id,))
        c.execute("DELETE FROM alerts WHERE device_id=?", (dev_id,))
        c.execute("DELETE FROM presence WHERE device_id=?", (dev_id,))
        c.execute("DELETE FROM devices WHERE id=?", (dev_id,))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clear", action="store_true")
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    db.init()
    random.seed(7)
    with db.session() as c:
        clear(c)
        if args.clear:
            db.set_status(c, mode="", last_run="0", last_new="0")
            print("Demo data removed.")
            return
        if not db.list_places(c):
            for name, (lat, lon, r) in PLACES.items():
                db.add_place(c, name, lat, lon, r, alert=1 if name in ("Home", "Office") else 0)
        now = time.time()
        today0 = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        total = 0
        for dev_id, name in DEMO_DEVICES:
            db.upsert_device(c, dev_id, name)
            pts = []
            for d in range(args.days, -1, -1):
                day_plan(pts, today0 - d * 86400, dev_id)
            pts = [p for p in pts if p["ts"] <= now - 120]
            new = db.insert_points(c, dev_id, pts)
            events.handle_new_points(c, dev_id, name, new, notify=False)
            total += len(new)
            print(f"{name}: {len(new)} points")
        db.set_status(c, last_run=int(now), last_new=total, last_error="", mode="demo")
    print("Done. Now run:  python server.py   and open http://localhost:8080")


if __name__ == "__main__":
    main()
