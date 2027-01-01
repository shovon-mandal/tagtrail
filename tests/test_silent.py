"""The bike while its GPS tracker is silent (no power, no network): its way and its km are those of the backup tag
(tagpath.fill), and the readings of the bike's meter put them right (garage.match_meter). Made-up days whose true way
is known.
Run:  python3 -m unittest tests.test_silent"""
import csv
import datetime
import io
import json
import math
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_track import parked, ride, spot                       # noqa: E402  (first: it sets the test database)
from test_tagpath import BACK, KM, OFFICE, OUT, corner          # noqa: E402
from test_day_km import screens                                 # noqa: E402
import db        # noqa: E402
import features  # noqa: E402
import garage    # noqa: E402
import gps       # noqa: E402
import roads     # noqa: E402
import routing   # noqa: E402
import server    # noqa: E402
import tagpath   # noqa: E402
import track     # noqa: E402

BIKE, TAG, OTHER = "gps:1", "tag-1", "tag-2"
SEEN = (8, 9.05, 9.5, 12, 14.5, 17.06, 17.5, 20)                # when phones pass the tag


class Board(unittest.TestCase):
    """Six days behind it. On each of them the bike rides 4 km to the office at 9, and back home at 17."""
    DAYS = 6

    def setUp(self):
        if os.path.exists(db.DB_PATH):
            os.remove(db.DB_PATH)
        db.init()
        tagpath._kept.clear(), track._days.clear()                  # kept in memory, and this is another database
        self.app, self.rnd = server.app.test_client(), random.Random(5)
        self.first = datetime.date.today() - datetime.timedelta(days=self.DAYS)
        self.clock = track.midnight(datetime.date.today()) + 22 * 3600
        for p in (mock.patch("time.time", lambda: self.clock), mock.patch.object(routing, "_osrm", corner)):
            p.start()
            self.addCleanup(p.stop)
        with db.session() as c:
            db.upsert_device(c, BIKE, "Bike", source="gps")
            db.upsert_device(c, TAG, "Tag")
            db.set_settings(c, {"backup_tag": TAG})

    def date(self, day):
        return self.first + datetime.timedelta(days=day)

    def at(self, day, hour):
        return int(track.midnight(self.date(day)) + hour * 3600)

    def place(self, hour):
        """Where the bike is at this time of the day, metres east and north of home. It rides 10 m/s."""
        for start, streets, (x, y) in ((17, BACK, OFFICE), (9, OUT, (0, 0))):
            if hour >= start:
                left = (hour - start) * 36000
                for heading, metres in streets:
                    go = min(left, metres)
                    x, y, left = x + go * math.sin(math.radians(heading)), y + go * math.cos(math.radians(heading)), left - go
                return x, y
        return 0, 0

    def tracker(self, c, day, *heard):
        """What the tracker sends on this day, or in these hours of it: [(from, until), ...]. Where the bike stands that is
        a word every 30 minutes, with the engine off."""
        pts = []
        for streets, start, came in ((OUT, 9, (0, 0)), (BACK, 17, OFFICE)):
            way = ride(streets, start=self.at(day, start), came=came)
            for p in way:
                p["extra"]["ignition"] = p["speed"] > 0
            pts += way
        pts += parked((0, 0), self.at(day, 0), 32340, 1800) + parked(OFFICE, self.at(day, 9.25), 27800, 1800) + parked((0, 0), self.at(day, 17.25), 24200, 1800)
        db.insert_points(c, BIKE, [p for p in pts if any(self.at(day, a) <= p["ts"] < self.at(day, b) for a, b in heard or ((0, 24),))])

    def tag(self, c, day, *hours, tag=TAG, at=None, off=25):
        """Phones pass the tag at these times, on the bike or, off it, `at` another place."""
        out = []
        for h in hours or SEEN:
            x, y = at or self.place(h)
            out.append({**spot(x + self.rnd.uniform(-off, off), y + self.rnd.uniform(-off, off)), "ts": self.at(day, h), "accuracy": 40.0, "own_report": 0})
        db.insert_points(c, tag, out)

    def week(self, *silent, **parts):
        """Every day as it was, and the tag on the bike. `silent`: days without a word of the tracker; parts: d2=[(0, 9)], what is
        heard of it on day 2."""
        with db.session() as c:
            for d in range(self.DAYS):
                if f"d{d}" in parts:
                    self.tracker(c, d, *parts[f"d{d}"])
                elif d not in silent:
                    self.tracker(c, d)
                self.tag(c, d)
        self.look_up()

    def look_up(self):
        """The roads are asked for in the background, step by step."""
        for _ in range(200):
            if roads.work() > 20:
                return
        self.fail("the roads never end")

    def screens(self, day):
        return screens(self.app, BIKE, self.date(day))

    def get(self, path, **q):
        return self.app.get(path, query_string={"device": BIKE, **q}).get_json()

    def day(self, day):
        return self.get("/api/day", date=self.date(day).isoformat())


class Silent(Board):
    def test_without_power_all_day(self):
        self.week(2)
        self.assertEqual([round(self.screens(d), 1) for d in (1, 2, 3)], [8.0, 8.0, 8.0])
        day, before = self.day(2), self.day(1)
        self.assertAlmostEqual(day["km"], 2 * KM, delta=.1)
        self.assertEqual((day["tag_km"], day["reports"], day["stops"], day["engine_minutes"]), (day["km"], 0, 3, 0))
        self.assertEqual((before["tag_km"], len(before["rides"]), before["stops"]), (0, 2, 3))
        self.assertEqual([(round(r["km"], 1), r["tag_km"]) for r in day["rides"]], [(KM, day["rides"][0]["km"]), (KM, day["rides"][1]["km"])])
        with db.session() as c:
            text = features.build_summary(c, self.at(2, 0), self.at(3, 0)).split("\n")[0]
            self.assertAlmostEqual(features.day_item(c, TAG, self.date(2))["km"], day["km"], delta=.02)      # the tag's own page says the same
        self.assertIn("Bike: 8.0 km (estimated from the backup tag), 3 stops", text)
        got = self.get("/api/track", **{"from": self.at(2, 0), "to": self.at(3, 0) - 1})
        self.assertEqual((got["summary"]["tag_m"], got["summary"]["missing"]), (got["summary"]["distance_m"], 0))
        self.assertEqual([(s["reports"], s.get("tag", False)) for s in got["stops"]], [(0, False), (0, True), (0, True)])      # (the tracker knew where it was at night)
        self.assertEqual({p["by"] for p in got["clean"] if p["m"]}, {"road"})
        self.assertEqual([p["seen"] for p in got["clean"] if p.get("seen")], [self.at(2, h) for h in (9.05, 9.5, 17.06, 17.5)])
        r = self.get("/api/report", **{"from": self.date(1).isoformat(), "to": self.date(3).isoformat()})
        self.assertEqual([x.get("tag_km", 0) for x in r["days"]] + [r["totals"]["tag_km"]], [0, day["km"], 0, round(day["km"], 1)])
        rows = list(csv.DictReader(io.StringIO(self.app.get("/api/report", query_string={
            "device": BIKE, "from": self.date(1).isoformat(), "to": self.date(2).isoformat(), "format": "csv"}).get_data(as_text=True))))
        self.assertEqual([(float(x["gps_km"]), float(x["backup_tag_km"])) for x in rows[:2]], [(before["km"], 0), (0, day["km"])])

    def test_from_the_middle_of_a_ride(self):
        """The power goes on the way to the office, and comes back in the evening."""
        self.week(d2=[(0, 9.04), (17.8, 24)])
        day = self.day(2)
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.15)
        self.assertAlmostEqual(day["tag_km"], 2 * KM - 1.44, delta=.15)
        self.assertAlmostEqual(sum(r["km"] for r in day["rides"]), day["km"], delta=.05)
        self.assertTrue(all(abs(self.screens(d) - 2 * KM) < .05 and not self.day(d)["tag_km"] for d in (0, 1, 3, 4, 5)))

    def test_over_some_nights(self):
        """Silent from the office on, for two days and a half. What the tag tells falls on the day on which it was so."""
        self.week(3, d2=[(0, 12)], d4=[(12, 24)])
        self.assertEqual([round(self.screens(d), 1) for d in range(self.DAYS)], [8.0] * self.DAYS)
        self.assertEqual([round(self.day(d)["tag_km"], 1) for d in range(self.DAYS)], [0, 0, 4.0, 8.0, 4.0, 0])
        whole = self.get("/api/track", **{"from": self.at(0, 0), "to": self.at(6, 0) - 1})["summary"]
        self.assertAlmostEqual(whole["distance_m"] / 1000, sum(self.screens(d) for d in range(self.DAYS)), delta=.05)

    def test_a_tracker_that_is_heard_knows_better(self):
        """The bike stands at home. The tag was taken along in a bag, and phones are wrong about their place now and then."""
        with db.session() as c:
            for d in range(self.DAYS):
                if d % 2:
                    db.insert_points(c, BIKE, parked((0, 0), self.at(d, 0), 86000, 1800))
                else:                                                                       # it answers, but tells no place
                    db.insert_points(c, BIKE, parked((0, 0), self.at(d, 0), 3600, 1800))
                    for m in range(0, 1420, 10):
                        gps.record_reply(c, BIKE, self.at(d, m / 60), "Charging:12.6V; ACC:OFF; GPRS:Link Up; GPS:OFF;")
                self.tag(c, d, 8, 20)
                self.tag(c, d, 10, 11, 12, 13, 14, 15, at=(3000, 2000))
                self.tag(c, d, 16, at=(-2500, 700))
        self.look_up()
        self.assertEqual([self.screens(d) for d in range(self.DAYS)], [0] * self.DAYS)
        self.assertEqual([self.day(d)["tag_km"] for d in range(self.DAYS)], [0] * self.DAYS)

    def test_a_tracker_that_sleeps_when_parked(self):
        """It is heard only on the way, so hours without a word are nothing special. A day without one is."""
        with db.session() as c:
            for d in range(self.DAYS):
                if d != 3:
                    self.tracker(c, d, (9, 9.2), (17, 17.2))
                self.tag(c, d)
                self.tag(c, d, 13, at=(-900, 2500))                                          # a phone that was wrong
        self.look_up()
        self.assertEqual([round(self.screens(d), 1) for d in range(self.DAYS)], [8.0] * self.DAYS)
        self.assertEqual([round(self.day(d)["tag_km"], 1) for d in range(self.DAYS)], [0, 0, 0, 8.0, 0, 0])

    def test_phones_that_are_wrong_about_their_place(self):
        """The bike stands at home all day, without a word of its tracker. One report elsewhere is a mistake, and so are two
        that do not agree. Two from the same place are a visit there."""
        for seen, km in (([(18, (-900, 2500))], 0), ([(18, (500, -200)), (18.25, (-300, 450))], 0), ([(18, (1500, 0)), (18.25, (1510, 20))], 3)):
            with self.subTest(seen=seen):
                self.setUp()
                with db.session() as c:
                    for d in range(self.DAYS):
                        if d != 2:
                            self.tracker(c, d)
                            self.tag(c, d)
                    self.tag(c, 2, 8, 12, 16, 20, at=(0, 0))
                    for hour, at in seen:
                        self.tag(c, 2, hour, at=at)
                self.look_up()
                self.assertAlmostEqual(self.screens(2), km, delta=.2)

    def test_the_tag_was_not_on_the_bike_then(self):
        """It was hidden there later, or taken off for some days: phones see it far from the bike before its tracker falls silent."""
        with db.session() as c:
            for d in range(self.DAYS):
                self.tracker(c, d, *([(0, 12)] if d == 2 else [(12, 24)] if d == 3 else []))
                self.tag(c, d, 7, 10, 11, 13, 15, 16, 19, 21, at=(4000 + 900 * d, 5000))
        self.look_up()
        self.assertEqual([round(self.screens(d), 1) for d in range(self.DAYS)], [8.0, 8.0, 4.0, 4.0, 8.0, 8.0])     # (only the way between its own spots)
        self.assertEqual([self.day(d)["tag_km"] for d in range(self.DAYS)], [0] * self.DAYS)

    def test_a_tracker_that_reported_less_before(self):
        """It was heard only on the way at first, and now all the time: those first days are no silence."""
        self.DAYS, self.first = 20, datetime.date.today() - datetime.timedelta(days=20)
        with db.session() as c:
            for d in range(self.DAYS):
                self.tracker(c, d, *([(9, 9.2), (17, 17.2)] if d < 10 else []))
                self.tag(c, d)
            garage.update_gps_km(c)
            dark = {r["day"]: r["dark"] for r in c.execute("SELECT day, dark FROM garage_km")}
        self.assertEqual([dark[self.date(d).isoformat()] for d in (*range(1, 9), *range(11, 20))], [0] * 17)

    def test_right_now(self):
        """Today: the bike goes on, its tracker does not. Then the network is back, and the tracker sends what it kept."""
        self.week()
        today = self.DAYS
        for hour, km, told in ((9.2, 1.44, 0), (12.1, KM, KM - 1.44), (18, 2 * KM, 2 * KM - 1.44)):
            self.clock = self.at(today, hour)
            with db.session() as c:
                self.tracker(c, today, (0, 9.04))
                if told:
                    self.tag(c, today, *(h for h in SEEN if h < hour))
            self.look_up()
            day = self.day(today)
            self.assertAlmostEqual(day["km"], km, delta=.15, msg=hour)
            self.assertAlmostEqual(day["tag_km"], told, delta=.15, msg=hour)
        share = self.app.post("/api/shares", json={"device": BIKE, "hours": 2}).get_json()
        token = (share if isinstance(share, list) else share.get("shares") or [share])[0]["token"]
        x, y = self.place(9.04)
        end = self.app.get(f"/s/{token}/data").get_json()["trail"]
        self.assertTrue(not end or track.dist(dict(zip(("lat", "lon"), end[-1])), spot(x, y)) < 30)          # others do not see where the tag is
        with db.session() as c:
            self.tracker(c, today, (0, 18))
        day = self.day(today)
        self.assertAlmostEqual(day["km"], 2 * KM, delta=.05)
        self.assertEqual(day["tag_km"], 0)

    def test_news_that_come_late(self):
        """The day is measured already. Then a phone that had no network tells of the tag, and days later the tracker's own fixes come."""
        with db.session() as c:
            for d in range(self.DAYS):
                if d != 2:
                    self.tracker(c, d)
                    self.tag(c, d)
        self.look_up()
        self.assertAlmostEqual(self.screens(2), 0, delta=.05)
        with db.session() as c:
            self.tag(c, 2)
        self.look_up()
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.1)
        self.assertEqual(self.day(2)["tag_km"], self.day(2)["km"])
        with db.session() as c:
            self.tracker(c, 2)
        self.look_up()
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.05)
        self.assertEqual(self.day(2)["tag_km"], 0)

    def test_which_tag_is_on_the_bike(self):
        """Nobody has said yet since when the first one is there, so it counts for all days. Another one counts from today on."""
        with db.session() as c:
            db.upsert_device(c, OTHER, "Other tag")
            db.set_settings(c, {"backup_tag": ""})
            for d in range(self.DAYS):
                self.tag(c, d, 10, 11, 12, 13, 14, tag=OTHER, at=(5000, 5000))
        self.week(2)
        self.assertEqual(self.screens(2), 0)
        for tag in (TAG, OTHER, ""):
            self.app.post("/api/settings", json={"backup_tag": tag})
            self.look_up()
            self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.1, msg=tag)
            self.assertAlmostEqual(self.screens(3), 2 * KM, delta=.05, msg=tag)
            if tag == TAG:                                                                  # some days go by
                with db.session() as c:
                    db.set_settings(c, {"backup_tags": json.dumps([[self.date(1).isoformat(), TAG]])})

    def test_the_owner_knows_better(self):
        self.week(2)
        said = self.app.post("/api/day/km", json={"device": BIKE, "date": self.date(2).isoformat(), "km": 9.5}).get_json()
        self.assertEqual((said["km"], said["typed"], said["by_meter"]), (9.5, True, False))
        self.assertAlmostEqual(said["tag_km"], 2 * KM, delta=.1)
        self.assertEqual(self.screens(2), 9.5)
        with db.session() as c:
            self.assertIn("Bike: 9.5 km, 3 stops", features.build_summary(c, self.at(2, 0), self.at(3, 0)))
        self.app.post("/api/day/km", json={"device": BIKE, "date": self.date(2).isoformat(), "km": None})
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.1)


class ByMeter(Board):
    """The bike's meter, read in the evening, counts like the road here. On the silent day the bike rode `more` km than phones saw."""
    def read(self, day, more=0, since=2, hour=21, odo=None):
        odo = odo or 20000 + 8 * (day + 1) + (more if day >= since else 0)
        r = self.app.post("/api/garage/log", json={"date": self.date(day).isoformat(), "at": self.at(day, hour), "cats": ["Odometer"], "odo": odo, "meter": True})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def ratio(self):
        with db.session() as c:
            return garage.meter_ratio(c)["x"]

    def test_a_detour_that_nobody_saw(self):
        self.week(2)
        self.read(0), self.read(1)
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.1)
        said = self.read(2, more=6)
        self.assertEqual(said["check"]["matched"], [self.date(2).isoformat()])
        self.assertAlmostEqual(said["check"]["est"], 2 * KM, delta=.1)
        km = self.screens(2)
        self.assertAlmostEqual(km, 14, delta=.5)
        day = self.day(2)
        self.assertEqual((day["by_meter"], round(day["gps_km"], 1), round(day["tag_km"], 1)), (True, 8.0, 8.0))
        with db.session() as c:
            self.assertIn(f"Bike: {km:.1f} km (by your bike's meter), 3 stops", features.build_summary(c, self.at(2, 0), self.at(3, 0)))
            self.assertAlmostEqual(garage.odometer(c)["now"], 20000 + 8 * 6 + 6, delta=1)
        for d in (3, 4, 5):
            self.read(d, more=6)
        self.assertAlmostEqual(self.screens(2), 14, delta=.5)
        self.assertEqual([round(self.screens(d), 1) for d in (0, 1, 3, 4, 5)], [8.0] * 5)      # measured all through: never touched
        self.assertAlmostEqual(self.ratio(), 1, delta=.01)                                     # nor is anything learnt from that day
        r = self.get("/api/report", **{"from": self.date(1).isoformat(), "to": self.date(3).isoformat()})
        self.assertEqual(([x.get("by_meter", False) for x in r["days"]], r["totals"]["tag_km"]), ([False, True, False], 0))

    def test_far_more_than_anybody_saw(self):
        """60 km more may be a long trip, or a typing mistake. The next reading tells."""
        self.week(2)
        for d, more, km in ((1, 0, 8), (2, 60, 8), (3, 60, 68), (4, 60, 68)):
            self.read(d, more=more)
            self.assertAlmostEqual(self.screens(2), km, delta=1, msg=d)
        self.assertAlmostEqual(self.ratio(), 1, delta=.01)

    def test_a_wrong_reading(self):
        for wrong in (20124, 20014):                                                            # 20024 it was
            with self.subTest(wrong=wrong):
                self.setUp()
                self.week(2)
                self.read(0), self.read(1), self.read(2, odo=wrong), self.read(3), self.read(4)
                self.assertEqual([round(self.screens(d)) for d in range(self.DAYS)], [8] * self.DAYS)

    def test_without_a_tag(self):
        """Nobody saw anything of that day. The meter knows."""
        with db.session() as c:
            db.set_settings(c, {"backup_tag": ""})
        self.week(2)
        self.read(1)
        self.assertEqual(self.screens(2), 0)
        self.read(2)
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.5)
        self.assertEqual([round(self.screens(d), 1) for d in (1, 3)], [8.0, 8.0])

    def test_two_silent_days_share_what_is_left(self):
        """Only the sum is known: 8 more on two days. Each of them gets a part of it."""
        self.week(2, 3)
        self.read(1), self.read(3, more=8), self.read(4, more=8)
        a, b = self.screens(2), self.screens(3)
        self.assertAlmostEqual(a + b, 24, delta=.7)
        self.assertGreater(min(a, b), 9)

    def test_it_is_taken_back(self):
        """When the reading is deleted, and when the tracker's own fixes come after all."""
        self.week(2)
        self.read(1)
        said = self.read(2, more=6)
        self.assertAlmostEqual(self.screens(2), 14, delta=.5)
        self.assertEqual(self.app.delete(f"/api/garage/log/{said['id']}").status_code, 200)
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.1)
        self.assertNotIn("by_meter", self.day(2))
        self.read(2, more=6)
        self.assertAlmostEqual(self.screens(2), 14, delta=.5)
        with db.session() as c:
            self.tracker(c, 2)
        self.look_up()
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.05)
        self.assertNotIn("by_meter", self.day(2))

    def test_the_owner_has_the_last_word(self):
        set_km = lambda km: self.app.post("/api/day/km", json={"device": BIKE, "date": self.date(2).isoformat(), "km": km}).get_json()
        self.week(2)
        self.read(1)
        set_km(11)
        self.read(2, more=6)
        self.read(3, more=6)
        self.assertEqual(self.screens(2), 11)
        said = set_km(None)                                                                     # the measured number is wanted, not the meter's
        self.assertEqual((said["typed"], said["by_meter"]), (False, False))
        self.read(4, more=6)
        self.assertAlmostEqual(self.screens(2), 2 * KM, delta=.1)

    def test_a_board_from_before(self):
        """The database of an older TagTrail gets what is new, and its days are measured again."""
        self.week(2)
        set_km = self.app.post("/api/day/km", json={"device": BIKE, "date": self.date(4).isoformat(), "km": 10})
        self.assertEqual(set_km.status_code, 200)
        with db.session() as c:
            for table, columns in (("own_km", ("auto",)), ("garage_km", ("est", "dark", "doubt"))):
                for name in columns:
                    c.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
            c.execute("UPDATE garage_km SET v=3, km=0 WHERE day=?", (self.date(2).isoformat(),))
            c.execute("DELETE FROM day_cache")
            c.execute("DELETE FROM report_cache")
            c.execute("DELETE FROM road_days")
        db.init()
        self.look_up()
        self.assertEqual([round(self.screens(d), 1) for d in range(self.DAYS)], [8.0, 8.0, 8.0, 8.0, 10, 8.0])
        self.read(1)
        self.read(2, more=6)
        self.assertAlmostEqual(self.screens(2), 14, delta=.5)
        self.assertEqual(self.screens(4), 10)


if __name__ == "__main__":
    unittest.main()
