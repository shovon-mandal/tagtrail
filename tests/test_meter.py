"""The odometer learns how much the bike's own meter differs from the GPS (garage.meter_ratio), and the mileage
that comes out of it, on made-up weeks whose true kilometres are known.
Run:  python3 -m unittest tests.test_meter"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_track import EAST, WEST, ride     # noqa: E402  (first: it sets the test database)
import db        # noqa: E402
import garage    # noqa: E402
import track     # noqa: E402

BIKE, KM = "gps:1", 24                      # rides a day: 12 km out in the morning, 12 km back in the evening


class Weeks(unittest.TestCase):
    """A bike that rides the same way every day."""

    def setUp(self):
        if os.path.exists(db.DB_PATH):
            os.remove(db.DB_PATH)
        db.init()
        with db.session() as c:
            db.upsert_device(c, BIKE, "Bike", source="gps")

    def weeks(self, c, days, counts=1.03, silent=()):
        """`days` days of riding until yesterday on a bike whose meter counts `counts` km per km."""
        self.first, self.counts = datetime.date.today() - datetime.timedelta(days=days), counts
        for d in range(days):
            if d not in silent:
                for hour, way, came in ((9, EAST, (0, 0)), (18, WEST, (12000, 0))):
                    db.insert_points(c, BIKE, ride([(way, 12000)], every=20, kmh=45, start=self.when(d, hour), came=came))

    def when(self, day, hour):
        return track.midnight(self.first + datetime.timedelta(days=day)) + hour * 3600

    def meter(self, day, hour):
        """What the bike's meter shows then."""
        return round(20000 + self.counts * (day * KM + 12 * ((hour >= 10) + (hour >= 19))))

    def fill(self, c, day, hour=12, odo=None, litres=None, meter=True, **more):
        """A refuel: the meter was read, or (meter=False) the GPS estimate was left in the form."""
        at = self.when(day, hour)
        eid = garage.add_entry(c, {"date": datetime.date.fromtimestamp(at).isoformat(), "at": at, "cats": ["Fuel"], "cost": 1000, "full": 1,
                                   "litres": litres, "odo": self.meter(day, hour) if odo is None else odo, "meter": meter, **more})
        self.fixed = garage.put_right(c, eid)
        return eid

    def odos(self, c):
        return [r["odo"] for r in c.execute("SELECT odo FROM garage_log ORDER BY at")]


class Meter(Weeks):
    def test_it_learns_and_keeps_up_with_the_meter(self):
        for counts in (1.03, .97, 1.0):
            with self.subTest(counts=counts):
                self.setUp()
                with db.session() as c:
                    self.weeks(c, 50, counts)
                    self.fill(c, 0)
                    self.assertEqual(garage.meter_ratio(c)["x"], 1)                 # one reading says nothing yet
                    self.fill(c, 5)
                    first = garage.meter_ratio(c)["x"]
                    for day in (14, 25, 36):
                        self.fill(c, day)
                    m, now = garage.meter_ratio(c), garage.odometer(c)
                self.assertTrue(abs(first - 1) <= abs(counts - 1) * .8 + .002, first)             # careful after 120 km
                self.assertAlmostEqual(m["x"], counts, delta=.003)
                self.assertEqual((m["own"], round(m["km"] / 10)), (False, 86))
                self.assertAlmostEqual(now["now"], self.meter(50, 0), delta=2)                    # 2 weeks later
                self.assertAlmostEqual(now["gps_km"], 13.5 * KM, delta=1.5)                       # the road km stay as they are
                self.assertAlmostEqual(now["logged"] + now["add_km"], now["now"], delta=.6)

    def test_what_it_does_not_learn_from(self):
        with db.session() as c:
            self.weeks(c, 60, silent=range(41, 48))
            self.fill(c, 0)
            self.fill(c, 8, odo=self.meter(8, 12) + 1000)                   # a typing mistake
            for day in (16, 26):
                self.fill(c, day)
            self.fill(c, 33, odo=self.meter(33, 12) - 9, meter=False)       # the GPS estimate, left in the form
            self.fill(c, 34, odo=self.meter(34, 12) - 9, meter=None)        # not known
            self.fill(c, 38)
            c.execute("UPDATE garage_log SET meter=1 WHERE odo=?", (self.meter(38, 12),))
            self.fill(c, 52)                                                # the tracker was off for a week
            self.assertAlmostEqual(garage.meter_ratio(c)["x"], 1.03, delta=.004)
            c.execute("UPDATE garage_km SET v=0")                           # an older way of measuring counted less
            self.assertEqual(garage.meter_ratio(c)["x"], 1)

    def test_a_ride_the_tracker_missed(self):
        """A day without a single report: what the meter counted then says nothing about the meter."""
        with db.session() as c:
            self.weeks(c, 30, silent=(11,))
            self.assertIsNone(garage.meter_ratio(c)["last"])
            self.fill(c, 0)
            self.assertIsNone(garage.meter_ratio(c)["last"])
            self.fill(c, 10)
            self.fill(c, 12)
            last = garage.meter_ratio(c)["last"]
            self.assertEqual((last["from"], last["to"], last["meter"], last["missed"]), (self.when(10, 12), self.when(12, 12), self.meter(12, 12) - self.meter(10, 12), True))
            self.assertAlmostEqual(last["gps"], KM, delta=.3)
            self.fill(c, 20)
            m = garage.meter_ratio(c)
            self.assertAlmostEqual(m["last"]["gps"], 8 * KM, delta=.5)
            self.assertEqual((m["last"]["meter"], m["last"]["missed"]), (self.meter(20, 12) - self.meter(12, 12), False))
            self.assertEqual(round(m["km"] / 10), 43)
            self.assertAlmostEqual(m["x"], 1.028, delta=.003)
            db.set_settings(c, {"meter_pct": "5"})
            self.assertEqual(garage.odometer(c)["meter"]["last"], m["last"])

    def test_saving_a_reading_compares_it(self):
        import server
        app = server.app.test_client()
        save = lambda day, hour, **more: app.post("/api/garage/log", json={"date": datetime.date.fromtimestamp(self.when(day, hour)).isoformat(),
            "at": self.when(day, hour), "cats": ["Odometer"], "odo": self.meter(day, hour), "meter": True, **more}).get_json()
        with db.session() as c:
            self.weeks(c, 10)
        self.assertIsNone(save(2, 8)["check"])
        r = save(2, 20)
        self.assertEqual((r["check"]["meter"], r["check"]["missed"]), (self.meter(2, 20) - self.meter(2, 8), False))
        self.assertAlmostEqual(r["check"]["gps"], KM, delta=.2)
        self.assertIsNone(save(6, 12, meter=False, cats=["Fuel"], cost=500)["check"])       # the estimate was left as it is
        self.assertEqual(app.get("/api/garage").get_json()["summary"]["odo"]["meter"]["last"]["id"], r["id"])
        self.assertIsNone(save(1, 8)["check"])                                              # not the newest reading

    def test_a_reading_typed_later_on_the_way(self):
        with db.session() as c:
            self.weeks(c, 50)
            for day, late in ((0, 0), (12, 12), (24, 0), (36, 0)):          # once written after the ride home
                self.fill(c, day, odo=self.meter(day, 12), at=self.when(day, 20 if late else 12))
            self.assertAlmostEqual(garage.meter_ratio(c)["x"], 1.03, delta=.004)

    def test_it_stays_known_when_the_positions_are_deleted(self):
        with db.session() as c:
            self.weeks(c, 40)
            for day in (0, 12, 24):
                self.fill(c, day)
            before = garage.meter_ratio(c)
            c.execute("DELETE FROM points WHERE ts < ?", (self.when(38, 0),))
            self.assertEqual(garage.meter_ratio(c), before)
            self.assertGreater(before["x"], 1.027)

    def test_days_measured_the_old_way(self):
        """After an update the stored days are measured again one by one. Asked in between, nothing wrong may stay."""
        with db.session() as c:
            self.weeks(c, 40)
            for day, hour in ((0, 20), (12, 12), (24, 12)):
                self.fill(c, day, hour)
            right = garage.meter_ratio(c)
            c.execute("UPDATE garage_log SET day_part=NULL")
            c.execute("UPDATE garage_km SET v=0, km=km*0.7")
            self.assertEqual(garage.meter_ratio(c)["x"], 1)
            for r in c.execute("SELECT day FROM garage_km").fetchall():
                garage.keep_day_km(c, datetime.date.fromisoformat(r["day"]))
            self.assertEqual(garage.meter_ratio(c), right)

    def test_an_update_does_not_forget_it(self):
        """A day that the version before measured well is good enough until it is measured again, and when its positions are gone."""
        with db.session() as c:
            self.weeks(c, 40)
            for day in (0, 12, 24):
                self.fill(c, day)
            right = garage.meter_ratio(c)
            self.assertGreater(right["x"], 1.02)
            c.execute("UPDATE garage_km SET v=?", (garage.GOOD_V,))
            self.assertEqual(garage.meter_ratio(c), right)
            db.set_settings(c, {"retention_days": "10"})
            c.execute("DELETE FROM points WHERE ts < ?", (self.when(30, 0),))
            for r in c.execute("SELECT day FROM garage_km").fetchall():
                garage.keep_day_km(c, datetime.date.fromisoformat(r["day"]))
            self.assertEqual({r["v"] for r in c.execute("SELECT v FROM garage_km")}, {track.VERSION})
            self.assertEqual(garage.meter_ratio(c), right)

    def test_positions_that_come_days_later(self):
        """The evening ride of the day of the last refuel was missing when the share of that day was worked out."""
        with db.session() as c:
            self.weeks(c, 40)
            for day in (0, 12, 24):
                self.fill(c, day)
            right, evening = garage.meter_ratio(c), db.get_points(c, BIKE, self.when(24, 16), self.when(24, 23))
            c.execute("UPDATE garage_log SET day_part=NULL")
            c.execute("DELETE FROM points WHERE ts BETWEEN ? AND ?", (self.when(24, 16), self.when(24, 23)))
            track.forget(c, BIKE, [self.when(24, 16)])
            garage.update_gps_km(c, since=self.first)
            garage.meter_ratio(c)                                           # the reading is at the end of that day now
            db.insert_points(c, BIKE, evening)
            garage.update_gps_km(c, since=self.first)
            self.assertEqual(garage.meter_ratio(c), right)

    def test_the_owner_can_set_it(self):
        with db.session() as c:
            self.weeks(c, 20)
            self.fill(c, 0)
            db.set_settings(c, {"meter_pct": "5"})
            o = garage.odometer(c)
            self.assertEqual((o["meter"]["own"], o["meter"]["x"]), (True, 1.05))
            self.assertAlmostEqual(o["now"], 20000 + self.counts * 12 + 1.05 * 19.5 * KM, delta=2)
            self.assertAlmostEqual(garage.odo_on(c, (self.first + datetime.timedelta(days=9)).isoformat()),
                                   20000 + self.counts * 12 + 1.05 * 9.5 * KM, delta=2)
            self.assertIsNone(garage.odo_on(c, (self.first - datetime.timedelta(days=1)).isoformat()))       # no tracker yet

    def test_estimates_are_put_right_by_the_next_reading(self):
        """Three refuels with the GPS estimate, then the meter is read: the mileage of every tank comes out right."""
        with db.session() as c:
            self.weeks(c, 60)
            litres = lambda days: round(days * KM * self.counts / 40, 2)            # 40 km for a litre, by its meter
            self.fill(c, 0, litres=9)
            for day in (12, 24, 36):
                est = garage.odo_on(c, (self.first + datetime.timedelta(days=day)).isoformat())      # (the end of that day)
                self.fill(c, day, odo=est - 12, litres=litres(12), meter=False)
            off = [a - self.meter(d, 12) for a, d in zip(self.odos(c), (0, 12, 24, 36))]
            self.assertLess(off[-1], -20)                                   # 3 % of 860 km behind the meter
            self.fill(c, 48, litres=litres(12))
            self.assertEqual(self.fixed, 3)
            for odo, day in zip(self.odos(c), (0, 12, 24, 36, 48)):
                self.assertAlmostEqual(odo, self.meter(day, 12), delta=1)
            f = garage.summary(c)["fuel"]
            self.assertEqual([round(x["kmpl"]) for x in f["range"]["fills"] if x["kmpl"]], [40, 40, 40, 40])
            self.assertAlmostEqual(f["mileage_now"], 40, delta=.2)
            # and the owner's own readings are never touched
            self.fill(c, 30, odo=self.meter(30, 12) + 3)
            self.assertEqual(self.odos(c)[0], self.meter(0, 12))
            self.assertEqual(self.odos(c)[-1], self.meter(48, 12))

    def test_the_reserve_button_was_pressed_on_the_same_estimate(self):
        with db.session() as c:
            self.weeks(c, 30)
            self.fill(c, 0)
            for day, typed in ((10, 0), (11, 1), (22, 0), (23, None)):      # 0: the app's own number at that moment
                c.execute("INSERT INTO garage_reserve(at, odo, is_on, typed) VALUES (?,?,1,?)", (self.when(day, 12), self.meter(day, 12) - 9, typed))
            self.fill(c, 12, odo=self.meter(12, 12) - 9, meter=False)
            self.fill(c, 24)
            odos = [r["odo"] for r in c.execute("SELECT odo FROM garage_reserve ORDER BY at")]
            for odo, true in zip(odos, (self.meter(10, 12), self.meter(11, 12) - 9, self.meter(22, 12), self.meter(23, 12) - 9)):
                self.assertAlmostEqual(odo, true, delta=1)
            garage.set_reserve(c, True)
            garage.set_reserve(c, True, self.meter(29, 12))
            self.assertEqual([r["typed"] for r in c.execute("SELECT typed FROM garage_reserve WHERE at > ?", (self.when(29, 23),))], [1])

    def test_a_wrong_reading_changes_no_other_entry(self):
        with db.session() as c:
            self.weeks(c, 30)
            self.fill(c, 0)
            self.fill(c, 12, odo=self.meter(12, 12) - 15, meter=False)
            before = self.odos(c)
            eid = self.fill(c, 24, odo=self.meter(24, 12) + 1000)
            self.assertEqual((self.fixed, self.odos(c)[:2]), (0, before))
            garage.update_entry(c, eid, {"odo": self.meter(24, 12), "meter": True})
            garage.put_right(c, eid)
            self.assertAlmostEqual(self.odos(c)[1], self.meter(12, 12), delta=1)


if __name__ == "__main__":
    unittest.main()
