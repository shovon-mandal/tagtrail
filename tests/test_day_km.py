"""The km of a day corrected by hand in Reports (track.set_own_km): the same number on every screen and in the odometer.
Run:  python3 -m unittest tests.test_day_km"""
import datetime
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_meter import BIKE, KM, Weeks     # noqa: E402  (first: it sets the test database)
from test_track import EAST, WEST, ride    # noqa: E402
import db        # noqa: E402
import features  # noqa: E402
import garage    # noqa: E402
import gps       # noqa: E402
import roads     # noqa: E402
import routing   # noqa: E402
import server    # noqa: E402
import track     # noqa: E402


def screens(app, device, day, like=1.0):
    """The km of this day (a date) on every screen, one number if they agree. `like`: what one km of road counts there."""
    get = lambda path, **q: app.get(path, query_string={"device": device, **q}).get_json()
    iso, a, z = day.isoformat(), track.midnight(day), track.midnight(day + datetime.timedelta(days=1))
    with db.session() as c:
        garage.update_gps_km(c, since=day)
        row = c.execute("SELECT km FROM garage_km WHERE day=?", (iso,)).fetchone()
        name = db.get_device(c, device)["name"]
        text = next(x for x in features.build_summary(c, a, z).split("\n") if x.startswith(f"{name}: "))
    report = get("/api/report", **{"from": iso, "to": iso})
    csv = app.get("/api/report", query_string={"device": device, "from": iso, "to": iso, "format": "csv"}).get_data(as_text=True).split("\r\n")
    found = [report["days"][0]["km"], report["totals"]["km"], get("/api/day", date=iso)["km"],
             next(x["km"] for x in get("/api/day/all", date=iso)["devices"] if x["id"] == device),
             next(d["km"] for d in get("/api/calendar", month=iso[:7])["days"] if d["date"] == iso),
             get("/api/track", **{"from": a, "to": z - 1})["summary"]["distance_m"] / 1000, float(csv[1].split(",")[1]),
             0 if "not seen" in text else float(text.split(": ")[1].split(" km")[0]), get("/api/day/km", date=iso)["km"]] + ([row["km"] * like] if row else [])
    return found[0] if max(found) - min(found) < .06 else found


class DayKm(Weeks):
    def setUp(self):
        super().setUp()
        self.app = server.app.test_client()
        self.clock = track.midnight(datetime.date.today()) + 20 * 3600          # 8 PM
        p = mock.patch("time.time", lambda: self.clock)
        p.start()
        self.addCleanup(p.stop)

    def iso(self, day):
        return (self.first + datetime.timedelta(days=day)).isoformat()

    def set(self, day, km, **more):
        r = self.app.post("/api/day/km", json={"device": BIKE, "date": self.iso(day), "km": km, **more})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def ask(self, day):
        return self.app.get("/api/day/km", query_string={"device": BIKE, "date": self.iso(day)}).get_json()

    def screens(self, day, like=1.0):
        return screens(self.app, BIKE, self.first + datetime.timedelta(days=day), like)

    def odo(self):
        with db.session() as c:
            return garage.odometer(c)

    def test_every_screen_and_back(self):
        with db.session() as c:
            self.weeks(c, 8)
        before = self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(2), "to": self.iso(6)}).get_json()
        self.assertAlmostEqual(self.screens(4), KM, delta=.1)
        said = self.set(4, 40.25)
        self.assertEqual((said["km"], said["typed"]), (40.25, True))
        self.assertAlmostEqual(said["gps_km"], KM, delta=.1)
        self.assertEqual(self.screens(4), 40.25)
        r = self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(2), "to": self.iso(6)}).get_json()
        day = r["days"][2]
        self.assertEqual([d["date"] for d in r["days"] if "gps_km" in d], [self.iso(4)])
        self.assertAlmostEqual(r["totals"]["km"], before["totals"]["km"] - day["gps_km"] + 40.25, delta=.11)
        self.assertEqual({k: v for k, v in day.items() if k not in ("km", "gps_km")}, {k: v for k, v in before["days"][2].items() if k != "km"})
        self.assertEqual(day["gps_km"], before["days"][2]["km"])                 # the rides stay the GPS's
        self.assertAlmostEqual(self.screens(3), KM, delta=.1)
        self.set(4, 0)
        self.assertEqual(self.screens(4), 0)
        self.assertFalse(self.set(4, None)["typed"])
        self.assertEqual(self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(2), "to": self.iso(6)}).get_json(), before)

    def test_every_page_counts_like_the_meter(self):
        """The bike's meter counts 5 % more than the road. The owner reads it every evening, and after some days every page
        says what that meter says. What is stored is the road, so the odometer does not count the 5 % twice."""
        with db.session() as c:
            self.weeks(c, 8, counts=1.05)
            db.upsert_device(c, "tag1", "Tag")
            db.insert_points(c, "tag1", [{"ts": self.when(d, h), "lat": p["lat"], "lon": p["lon"], "accuracy": 40.0, "own_report": 0}
                                         for d in range(8) for h in (8, 12, 20) for p in [db.points_around(c, BIKE, self.when(d, h), -1) or db.points_around(c, BIKE, self.when(d, h), 1)] for p in p])
            db.set_settings(c, {"backup_tag": "tag1"})
        self.assertAlmostEqual(self.screens(4), KM, delta=.1)                       # nothing is known yet
        off = []
        with db.session() as c:
            for day in range(6):
                self.fill(c, day, 20, cats=["Odometer"], cost=0)
                off.append(abs(garage.meter_ratio(c)["x"] - 1.05))
        self.assertLess(off[2], .02)                                                # after two days ...
        self.assertLess(off[5], .008)                                               # ... and after five
        x = 1.05 - off[5]
        for day in (2, 4, 7):
            self.assertAlmostEqual(self.screens(day, x), KM * 1.05, delta=.3)
        with db.session() as c:
            self.assertAlmostEqual(features.day_item(c, "tag1", self.first + datetime.timedelta(days=4))["km"], KM * 1.05, delta=.3)     # it rode along
            over = {d["id"]: d["km"] for d in features.day_overview(c, self.iso(4))["devices"]}
            self.assertAlmostEqual(over["tag1"], over[BIKE], delta=.02)
            self.assertAlmostEqual(garage.odometer(c)["now"], self.meter(8, 0), delta=1)
        day = self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(4), "to": self.iso(4)}).get_json()
        self.assertAlmostEqual(sum(r["km"] for r in day["days"][0]["rides"]), day["days"][0]["km"], delta=.03)
        self.assertAlmostEqual(day["days"][0]["road_km"], KM, delta=.1)
        self.assertAlmostEqual(day["like_meter"], 100 * (x - 1), delta=.06)
        ask = self.ask(4)
        self.assertEqual((ask["km"], ask["road_km"], ask["pct"]), (day["days"][0]["km"], day["days"][0]["road_km"], day["like_meter"]))
        # km typed by the owner are the meter's already, and the tag that rode along has them, too
        self.set(4, 40)
        self.assertEqual(self.screens(4, 1), 40)
        with db.session() as c:
            self.assertAlmostEqual(features.day_item(c, "tag1", self.first + datetime.timedelta(days=4))["km"], 40, delta=.1)
            self.assertAlmostEqual(features.day_overview(c, self.iso(4))["devices"][1]["km"], 40, delta=.1)
        self.set(4, None)
        self.assertAlmostEqual(self.screens(4, x), KM * 1.05, delta=.3)
        # the length of the road instead
        self.app.post("/api/settings", json={"km_like_meter": "0"})
        self.assertAlmostEqual(self.screens(4), KM, delta=.1)
        with db.session() as c:
            self.assertAlmostEqual(garage.odometer(c)["now"], self.meter(8, 0), delta=1)

    def test_another_bikes_tracker_has_another_meter(self):
        with db.session() as c:
            self.weeks(c, 3)
            db.upsert_device(c, "gps:2", "Other bike", source="gps")
            c.execute("UPDATE devices SET created_at=(SELECT MAX(created_at) FROM devices)+60 WHERE id='gps:2'")
            db.insert_points(c, "gps:2", ride([(EAST, 12000)], every=20, kmh=45, start=self.when(1, 9)))
            db.set_settings(c, {"meter_pct": "5"})
            day = self.first + datetime.timedelta(days=1)
            self.assertAlmostEqual(features.day_item(c, "gps:2", day)["km"], 12, delta=.1)
            self.assertAlmostEqual(track.journey(c, "gps:2", self.when(1, 0), self.when(2, 0) - 1)["m"], 12000, delta=100)
            self.assertAlmostEqual(features.day_item(c, BIKE, day)["km"], 1.05 * KM, delta=.1)

    def test_what_is_refused(self):
        with db.session() as c:
            self.weeks(c, 3)
            db.upsert_device(c, "tag1", "Tag")
        for wrong in ({"km": "abc"}, {"km": -1}, {"km": 2001}, {"km": [1]}, {"date": self.iso(4)}, {"date": "yesterday"}, {"device": "tag1"}, {"device": "gps:9"}):
            r = self.app.post("/api/day/km", json={"device": BIKE, "date": self.iso(1), "km": 5, **wrong})
            self.assertEqual((r.status_code, bool(r.get_json()["error"])), (400, True), wrong)
        with db.session() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM own_km").fetchone()[0], 0)

    def test_the_odometer_counts_them_as_the_meter_does(self):
        with db.session() as c:
            self.weeks(c, 8)
            self.fill(c, 2)
            db.set_settings(c, {"meter_pct": "5"})
        a = self.odo()
        self.set(4, 40)
        b = self.odo()
        self.assertAlmostEqual(b["add_km"] - a["add_km"], 40 - 1.05 * KM, delta=.2)
        self.assertEqual((b["own_km"], a["own_km"]), (40, 0))
        self.assertAlmostEqual(b["gps_km"], a["gps_km"] - KM, delta=.2)
        self.set(1, 100)                                                        # before the reading
        self.assertEqual(self.odo(), b)
        self.set(2, 50)                                                         # half of that day was before it
        self.assertAlmostEqual(self.odo()["add_km"] - b["add_km"], 25 - 1.05 * 12, delta=.2)
        self.set(2, None)
        self.set(4, None)
        self.assertEqual(self.odo(), a)

    def test_today(self):
        """The meter was read and the km were typed in the evening; then it rides on, and positions of the afternoon arrive."""
        def more(hour, way, came):
            with db.session() as c:
                db.insert_points(c, BIKE, ride([(way, 12000)], every=20, kmh=45, start=self.when(8, hour), came=came))
        with db.session() as c:
            self.weeks(c, 8)
            self.meter = lambda *_: 20300
        more(9, EAST, (0, 0))
        with db.session() as c:
            self.fill(c, 8, 19)
        self.assertEqual(self.odo()["now"], 20300)
        self.set(8, 32)
        self.assertEqual((self.screens(8), self.odo()["now"]), (32, 20300))
        self.clock += 2 * 3600
        more(21, WEST, (12000, 0))
        self.assertAlmostEqual(self.screens(8), 44, delta=.1)
        self.assertEqual(self.odo()["now"], 20312)
        more(13, WEST, (12000, 0))                                              # there and back while it had no network
        more(15, EAST, (0, 0))
        self.assertAlmostEqual(self.screens(8), 44, delta=.1)
        self.assertAlmostEqual(self.ask(8)["gps_km"], 48, delta=.2)
        self.assertEqual(self.odo()["now"], 20312)

    def test_a_day_that_went_on_after_they_were_typed(self):
        with db.session() as c:
            self.weeks(c, 8)
            self.fill(c, 2)
            self.clock, now = self.when(5, 14), self.clock
            track.set_own_km(c, BIKE, self.first + datetime.timedelta(days=5), 20)
            self.clock = now
        self.assertAlmostEqual(self.screens(5), 32, delta=.1)
        o = self.odo()
        self.assertEqual(o["own_km"], 20)
        self.assertAlmostEqual(o["gps_km"], 12 + 4 * KM + 12, delta=.3)
        with db.session() as c:                                                 # its positions are deleted, the km stay
            row = tuple(c.execute("SELECT * FROM garage_km WHERE day=?", (self.iso(5),)).fetchone())
            db.set_settings(c, {"retention_days": "2"})
            db.prune(c)
            garage.keep_day_km(c, self.first + datetime.timedelta(days=5))
            self.assertEqual(tuple(c.execute("SELECT * FROM garage_km WHERE day=?", (self.iso(5),)).fetchone()), row)

    def test_the_tracker_was_dead_all_day(self):
        with db.session() as c:
            self.weeks(c, 8, silent=(4,))
            self.fill(c, 2)
        a = self.odo()["now"]
        self.assertEqual(self.screens(4), 0)
        self.set(4, 25)
        self.assertEqual((self.screens(4), self.odo()["now"]), (25, a + 25))
        r = self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(3), "to": self.iso(5)}).get_json()
        self.assertEqual([(d["km"] > 20, d["reports"] > 0) for d in r["days"]], [(True, True), (True, False), (True, True)])
        for hour, after in ((8, 25), (20, 0)):                                  # a reading before the ride, or after it
            with self.subTest(hour=hour), db.session() as c:
                c.execute("DELETE FROM garage_log")
                self.fill(c, 4, hour)
                o = garage.odometer(c)
                self.assertAlmostEqual(o["add_km"], after + 3 * KM, delta=.3)
                c.rollback()

    def test_the_meter_is_not_learnt_from_it(self):
        with db.session() as c:
            self.weeks(c, 40)
            for day in (0, 12, 24, 36):
                self.fill(c, day)
            m = garage.meter_ratio(c)
        self.assertEqual(round(m["km"] / 10), 86)
        self.set(5, 60)
        self.set(30, 12)
        with db.session() as c:
            x = garage.meter_ratio(c)
        self.assertEqual(round(x["km"] / 10), 29)                               # one stretch of the three is left
        self.assertAlmostEqual(x["x"], 1.025, delta=.005)
        self.assertEqual(x["last"], m["last"])                                  # still compared with what the GPS measured

    def test_estimates_move_along(self):
        """Day 4 had 12 km more, there and back, that the tracker did not see. Then a refuel with the GPS's estimate."""
        true = lambda day: self.meter(day, 12) + 12 * self.counts
        with db.session() as c:
            self.weeks(c, 12)
            self.fill(c, 2, litres=5)
            self.fill(c, 6, odo=self.meter(2, 12) + 4 * KM, litres=2, meter=False)
            c.execute("INSERT INTO garage_reserve(at, odo, is_on, typed) VALUES (?,?,1,0)", (self.when(5, 12), self.meter(2, 12) + 3 * KM))
        before = self.odo()["now"]
        self.set(4, (KM + 12) * self.counts)
        with db.session() as c:
            self.assertAlmostEqual(self.odos(c)[1], true(6), delta=3)            # (the meter's 3 % are not known yet)
            self.assertAlmostEqual(c.execute("SELECT odo FROM garage_reserve").fetchone()[0], true(5), delta=3)
        self.assertAlmostEqual(self.odo()["now"] - before, 13, delta=1)
        self.set(4, None)
        self.assertEqual(self.odo()["now"], before)
        with db.session() as c:                                                 # with a reading at both ends: exact
            self.fill(c, 8, odo=round(true(8)))
            self.assertGreater(abs(self.odos(c)[1] - true(6)), 3)
        self.set(4, (KM + 12) * self.counts)
        with db.session() as c:
            self.assertAlmostEqual(self.odos(c)[1], true(6), delta=1)

    def test_positions_that_come_late_move_an_estimate_too(self):
        with db.session() as c:
            self.weeks(c, 8)
            self.fill(c, 6)
            est = garage.odometer(c)["now"]
            self.fill(c, 8, 15, odo=est, meter=False)                           # this morning's ride is not there yet
            morning = ride([(EAST, 12000)], every=20, kmh=45, start=self.when(8, 9))
            gps._add_late(c, BIKE, morning)
        with mock.patch.object(routing, "_osrm", side_effect=OSError("no internet")):
            for _ in range(20):
                roads.work()
        self.assertEqual(self.odo()["now"], est + 12)

    def test_a_day_whose_positions_are_deleted(self):
        with db.session() as c:
            self.weeks(c, 12)
            self.fill(c, 1)
        before = self.screens(3)
        r0 = self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(3), "to": self.iso(3)}).get_json()["days"][0]
        with db.session() as c:
            db.set_settings(c, {"retention_days": "5"})
            db.prune(c)
        odo = self.odo()["now"]
        self.set(3, 31)
        r = self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(3), "to": self.iso(3)}).get_json()["days"][0]
        self.assertEqual((r["km"], r["gps_km"], r["max_speed"], len(r["rides"])), (31, r0["km"], r0["max_speed"], 2))
        self.assertEqual(self.ask(3)["km"], 31)
        self.assertAlmostEqual(self.odo()["now"], odo + 31 - KM, delta=1)
        self.set(3, 33)
        self.assertEqual(self.ask(3)["gps_km"], before)
        self.set(3, None)
        self.assertEqual((self.ask(3)["km"], self.ask(3)["typed"], self.odo()["now"]), (before, False, odo))
        self.assertEqual(self.app.get("/api/report", query_string={"device": BIKE, "from": self.iso(3), "to": self.iso(3)}).get_json()["days"][0], r0)

    def test_what_the_meter_says(self):
        with db.session() as c:
            self.weeks(c, 12)
            home = db.get_points(c, BIKE, self.when(4, 16), self.when(4, 23))
            c.execute("DELETE FROM points WHERE ts BETWEEN ? AND ?", (home[0]["ts"], home[-1]["ts"]))
        self.assertIsNone(self.ask(4)["meter"])
        true = self.meter(4, 23) - self.meter(4, 0)

        def read(*at):
            with db.session() as c:
                c.execute("DELETE FROM garage_log")
                for day, hour in at:
                    self.fill(c, day, hour)
            m = self.ask(4)["meter"]
            return m and (m["km"], m["from"]["at"], m["to"]["at"])
        self.assertEqual(read((4, 8), (4, 20)), (true, self.when(4, 8), self.when(4, 20)))
        self.assertEqual(read((3, 21), (4, 12), (5, 7)), (true, self.when(3, 21), self.when(5, 7)))
        self.assertEqual(read((2, 12), (4, 8), (4, 20), (6, 12)), (true, self.when(4, 8), self.when(4, 20)))
        self.assertIsNone(read((3, 12), (4, 20)))                               # it rode in between on the day before
        self.assertIsNone(read((4, 20)))
        km, a, z = read((5, 8), (5, 12), (4, 12), (4, 14))                      # its meter stood still: nothing between them
        self.assertEqual((a, z), (self.when(4, 12), self.when(5, 8)))
        self.assertAlmostEqual(km, true - self.meter(4, 12) + self.meter(4, 0) + 12, delta=1)


if __name__ == "__main__":
    unittest.main()
