"""The km of a Bluetooth tag (tagpath.py): with the GPS tracker it rides with, or along the roads between the places
where phones saw it. Made-up days whose true way is known.
Run:  python3 -m unittest tests.test_tagpath"""
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_track import EAST, NORTH, SOUTH, WEST, Days, parked, ride, spot     # noqa: E402  (first: it sets the test database)
from test_alerts import BIKE     # noqa: E402
import db        # noqa: E402
import features  # noqa: E402
import gps       # noqa: E402
import roads     # noqa: E402
import routing   # noqa: E402
import server    # noqa: E402
import track     # noqa: E402

TAG = "tag-1"
OUT, BACK, KM = [(NORTH, 1500), (EAST, 2500)], [(WEST, 2500), (SOUTH, 1500)], 4.0
OFFICE = (2500, 1500)                       # metres east and north of home


def corner(profile, pts, bearings=None):
    """A road service in a town whose roads run north-south and east-west: north or south first, then the rest."""
    legs = []
    for a, b in zip(pts, pts[1:]):
        legs.append({"coords": [[a["lat"], a["lon"]], [b["lat"], a["lon"]], [b["lat"], b["lon"]]], "snap_a": 5.0, "snap_b": 5.0})
    return legs


def no_internet(*_):
    raise OSError("no internet")


class Tag(Days):
    def setUp(self):
        super().setUp()
        self.rnd = random.Random(5)
        with db.session() as c:
            db.upsert_device(c, TAG, "Tag")
        p = mock.patch.object(routing, "_osrm", corner)
        p.start()
        self.addCleanup(p.stop)

    def seen(self, at, ts, off=25, accuracy=40, own=0):
        """A phone passes the tag, which is `at` metres east and north of home, and says it was here."""
        return {**spot(at[0] + self.rnd.uniform(-off, off), at[1] + self.rnd.uniform(-off, off)), "ts": int(ts), "accuracy": float(accuracy), "own_report": own}

    def bike(self, c, day, silent=False):
        """One day of the bike: 4 km to the office at 9, back home at 17."""
        db.insert_points(c, BIKE, parked((0, 0), self.at(day, 7), 7000, 1800)
                         + ([] if silent else ride(OUT, start=self.at(day, 9)) + ride(BACK, start=self.at(day, 17), came=OFFICE))
                         + parked((0, 0), self.at(day, 18), 7000, 1800))

    def tags(self, c, *reports):
        db.insert_points(c, TAG, list(reports))

    def backup(self, c, on=True):
        db.set_settings(c, {"backup_tag": TAG if on else ""})
        track.forget_all(c, tags_only=True)

    def km(self, c, device, *days):
        return [features.day_item(c, device, self.day + track.datetime.timedelta(days=d))["km"] for d in days]

    def look_up(self):
        """The roads are asked for in the background, step by step."""
        for _ in range(30):
            roads.work()

    # -------------------------------------------------------- on the bike
    def test_the_tag_hidden_on_the_bike(self):
        """It is seen three times a day and has the km of the tracker, on every page and also on a day nobody saw it."""
        with db.session() as c:
            for d in range(3):
                self.bike(c, d)
                if d != 1:
                    self.tags(c, self.seen((0, 0), self.at(d, 8)), self.seen((800, 1500), self.at(d, 9, 4)), self.seen((0, 0), self.at(d, 19)))
            self.backup(c)
            bike, tag = self.km(c, BIKE, 0, 1, 2), self.km(c, TAG, 0, 1, 2)
            j = track.journey(c, TAG, self.at(0, 0), self.at(3, 0) - 1)
            whole = track.journey(c, BIKE, self.at(0, 0), self.at(3, 0) - 1)
            over = {x["id"]: x for x in features.day_overview(c, self.day.isoformat())["devices"]}
            text = features.build_summary(c, self.at(1, 0), self.at(2, 0))
        self.assertAlmostEqual(bike[1], 2 * KM, delta=.05)
        for a, b in zip(bike[1:], tag[1:]):
            self.assertAlmostEqual(a, b, delta=.01)
        self.assertAlmostEqual(tag[0], 2 * KM, delta=.05)
        self.assertAlmostEqual(j["m"] / 1000, sum(tag), delta=.03)
        self.assertAlmostEqual(j["with_m"], j["m"], delta=1)
        self.assertEqual([round(p["m"]) for p in j["path"]][-300:], [round(p["m"]) for p in whole["path"]][-300:])
        self.assertEqual([round(s["minutes"] / 10) for s in j["stops"]][1:-1], [round(s["minutes"] / 10) for s in whole["stops"]][1:-1])
        self.assertEqual((over[TAG]["km"], over[TAG]["with_km"]), (tag[0], tag[0]))
        self.assertIn(f"Tag: {tag[1]:.1f} km", text)                            # (not "not seen")
        got = server.app.test_client().get("/api/track", query_string={"device": TAG, "from": self.at(0, 0), "to": self.at(1, 0) - 1}).get_json()
        self.assertEqual((got["summary"]["with_m"], got["summary"]["missing"]), (got["summary"]["distance_m"], 0))
        self.assertAlmostEqual(got["summary"]["distance_m"] / 1000, tag[0], delta=.006)
        self.assertEqual({p["by"] for p in got["clean"] if p["m"]}, {"gps"})
        self.assertEqual([p["seen"] for p in got["clean"] if p.get("seen")], [self.at(0, 8), self.at(0, 9, 4), self.at(0, 19)])

    def test_nobody_saw_it_since(self):
        with db.session() as c:
            for d in range(3):
                self.bike(c, d)
            self.tags(c, self.seen((0, 0), self.at(0, 8)), self.seen(OFFICE, self.at(0, 12)))
            self.backup(c)
            km = self.km(c, TAG, 0, 1, 2)
        self.assertAlmostEqual(km[0], 2 * KM, delta=.05)
        self.assertAlmostEqual(km[1], KM, delta=.05)                            # until 24 hours after it was seen
        self.assertEqual(km[2], 0)

    def test_a_tag_that_comes_along_now_and_then(self):
        """A bag, not set as the backup tag: it rides to the office with the bike and stays there."""
        with db.session() as c:
            for d in range(2):
                self.bike(c, d)
            self.tags(c, self.seen((0, 0), self.at(0, 8)), self.seen(OFFICE, self.at(0, 10)), self.seen(OFFICE, self.at(0, 18)),
                      self.seen(OFFICE, self.at(1, 8)), self.seen((0, 0), self.at(1, 19)))
        self.look_up()
        with db.session() as c:
            km, j = self.km(c, TAG, 0, 1), track.journey(c, TAG, self.at(0, 0), self.at(2, 0) - 1)
        self.assertAlmostEqual(km[0], KM, delta=.05)
        self.assertAlmostEqual(j["with_m"], KM * 1000, delta=60)
        self.assertAlmostEqual(km[1], KM, delta=.2)                             # nobody saw it leave the office: the road counts

    def test_always_beside_the_tracker(self):
        """Nobody said in Settings that it is on the bike, but it is seen nowhere else. One wrong report changes nothing."""
        with db.session() as c:
            for d in range(3):
                self.bike(c, d)
                self.tags(c, *(self.seen(at, self.at(d, h)) for at, h in (((0, 0), 7), ((0, 0), 8), (OFFICE, 10), (OFFICE, 15), ((0, 0), 18), ((0, 0), 19))))
            self.tags(c, self.seen((-900, 700), self.at(1, 12)))
            km = self.km(c, TAG, 1)
        self.assertAlmostEqual(km[0], 2 * KM, delta=.05)

    def test_taken_off_the_bike(self):
        """The bike stands at home, and the backup tag is seen again and again somewhere else. As long as the tracker is
        heard, the tag was off the bike. When it is silent all that time, the tag knows where the bike was."""
        for heard in (True, False):
            with self.subTest(heard=heard):
                self.setUp()
                with db.session() as c:
                    self.bike(c, 0)
                    self.bike(c, 1, silent=True)
                    for m in range(5, 600, 10) if heard else ():
                        gps.record_reply(c, BIKE, self.at(1, 8, m), "Charging:12.6V; ACC:OFF; GPRS:Link Up; GPS:OFF;")
                    self.tags(c, self.seen((0, 0), self.at(0, 19)), self.seen((0, 0), self.at(1, 8)), self.seen((0, 900), self.at(1, 12)),
                              self.seen((900, 1500), self.at(1, 12, 6)), self.seen(OFFICE, self.at(1, 12, 20)), self.seen(OFFICE, self.at(1, 14)))
                    self.backup(c)
                self.look_up()
                with db.session() as c:
                    j, bike = (track.journey(c, x, self.at(1, 0), self.at(2, 0) - 1) for x in (TAG, BIKE))
                self.assertAlmostEqual(j["m"] / 1000, KM if heard else 2 * KM, delta=.25)           # (at 18:00 the bike stands at home)
                self.assertEqual({p["by"] for p in j["path"] if p["m"] > 100}, {"road"})
                self.assertAlmostEqual(bike["m"] / 1000, 0 if heard else 2 * KM, delta=.25)
                self.assertAlmostEqual(bike["tag_m"], bike["m"], delta=1)

    def test_wrong_reports_of_the_backup_tag(self):
        """One far away now and then is a phone that was wrong about its place, or the tag of a passing friend."""
        with db.session() as c:
            for d in range(2):
                self.bike(c, d)
                self.tags(c, self.seen((0, 0), self.at(d, 8)), self.seen((3000, -2500), self.at(d, 8, 30)), self.seen(OFFICE, self.at(d, 11)),
                          self.seen((-1200, 300), self.at(d, 20)), self.seen((0, 0), self.at(d, 21)))
            self.backup(c)
            self.assertAlmostEqual(self.km(c, TAG, 1)[0], 2 * KM, delta=.05)

    def test_the_tracker_had_no_network(self):
        """The tracker is silent on the way out and is next heard at the office: where the tag was seen shows the way."""
        with db.session() as c:
            db.insert_points(c, BIKE, parked((0, 0), self.at(0, 7), 7000, 1800) + parked(OFFICE, self.at(0, 11), 7000, 1800))
            self.tags(c, self.seen((0, 0), self.at(0, 8)), self.seen((0, 1500), self.at(0, 9, 5)), self.seen(OFFICE, self.at(0, 12)))
            self.backup(c)
        self.look_up()
        with db.session() as c:
            self.assertAlmostEqual(self.km(c, TAG, 0)[0], KM, delta=.2)

    # -------------------------------------------------------- by itself
    def test_lying_still_adds_nothing(self):
        with db.session() as c:
            self.tags(c, *(self.seen((0, 0), self.at(0, 6) + n * 1500, off=min(a, 110), accuracy=a) for n, a in enumerate([20, 90, 40, 150, 60, 30, 100, 180, 25, 70] * 3)))
            self.tags(c, self.seen((800, 900), self.at(0, 12, 10)))             # and one wrong report
            j = track.journey(c, TAG, self.at(0, 0), self.at(1, 0) - 1)
        self.assertEqual(j["m"], 0)
        self.assertEqual(len(j["path"]), 1)
        self.assertAlmostEqual(track.dist(j["path"][0], spot(0, 0)), 0, delta=40)

    def trip(self, c, day, off=30):
        """By bus to the office at 10 (seen four times on the way) and home again at 15 (seen once)."""
        self.tags(c, *(self.seen(at, self.at(day, *when), off) for at, when in (
            ((0, 0), (8,)), ((0, 0), (9, 40)), ((0, 600), (10, 2)), ((0, 1400), (10, 5)), ((900, 1500), (10, 8)), ((1900, 1500), (10, 11)),
            (OFFICE, (10, 20)), (OFFICE, (12,)), (OFFICE, (14, 50)), ((0, 1100), (15, 9)), ((0, 0), (15, 20)), ((0, 0), (19,)))))

    def test_along_the_road(self):
        with db.session() as c:
            for d in range(2):
                self.trip(c, d)
            self.assertAlmostEqual(self.km(c, TAG, 0)[0], 2 * KM, delta=1.6)    # no road is known yet
        self.look_up()
        with db.session() as c:
            km, j = self.km(c, TAG, 0, 1), track.journey(c, TAG, self.at(0, 0), self.at(2, 0) - 1)
        for x in km:
            self.assertAlmostEqual(x, 2 * KM, delta=.4)
        self.assertAlmostEqual(j["m"] / 1000, sum(km), delta=.03)
        self.assertEqual((j["missing"], j["with_m"]), ([], 0))
        self.assertEqual([round(track.dist(s, spot(*at)) / 100) for s, at in zip(j["stops"][:3], ((0, 0), OFFICE, (0, 0)))], [0, 0, 0])

    def test_no_internet(self):
        with mock.patch.object(routing, "_osrm", no_internet), db.session() as c:
            self.trip(c, 0)
            self.assertAlmostEqual(self.km(c, TAG, 0)[0], 2 * KM, delta=1.6)
        got = server.app.test_client()
        with mock.patch.object(routing, "_osrm", no_internet):
            r = got.get("/api/route", query_string={"device": TAG, "from": self.at(0, 0), "to": self.at(1, 0) - 1})
        self.assertEqual((r.status_code, r.get_json()["summary"]["missing"] > 0), (200, True))

    def test_somebody_looks_at_it(self):
        """The map asks for the roads at once, and once: the answer is the whole track with them."""
        with db.session() as c:
            self.trip(c, 0)
        asked = []
        with mock.patch.object(routing, "_osrm", lambda *a: asked.append(1) or corner(*a)):
            ask = lambda: server.app.test_client().get("/api/route", query_string={"device": TAG, "from": self.at(0, 0), "to": self.at(1, 0) - 1}).get_json()
            r = ask()
            n = len(asked)
            self.assertEqual(ask(), r)
        self.assertEqual((r["summary"]["missing"], len(asked)), (0, n))
        self.assertAlmostEqual(r["summary"]["distance_m"], 2000 * KM, delta=400)
        self.assertEqual(len(r["legs"]), len(r["clean"]) - 1)
        self.assertTrue(all(l["routed"] and not l["gap"] for l in r["legs"]))

    def test_a_longer_way_that_was_seen(self):
        """It did not take the short road: a report far from it, on the way, makes the road go by there."""
        with db.session() as c:
            self.tags(c, self.seen((0, 0), self.at(0, 8)), self.seen((0, 0), self.at(0, 9)), self.seen((2500, -900), self.at(0, 9, 12), own=1),
                      self.seen(OFFICE, self.at(0, 9, 20)), self.seen(OFFICE, self.at(0, 11)))
        self.look_up()
        with db.session() as c:
            self.assertAlmostEqual(self.km(c, TAG, 0)[0], (900 + 2500 + 2400) / 1000, delta=.2)

    # -------------------------------------------------------- stored days
    def test_news_of_the_day_before(self):
        """Only the next report, a day later, says that it had come along."""
        with db.session() as c:
            self.bike(c, 0)
            self.bike(c, 1)
            self.tags(c, self.seen((0, 0), self.at(0, 8)))
            self.assertEqual(self.km(c, TAG, 0), [0])
            self.tags(c, self.seen(OFFICE, self.at(1, 12)))
            self.assertAlmostEqual(self.km(c, TAG, 0)[0], 2 * KM, delta=.05)
            self.assertAlmostEqual(self.km(c, TAG, 1)[0], KM, delta=.05)

    def test_positions_of_the_tracker_that_come_later(self):
        with db.session() as c:
            fixes = ride(OUT, start=self.at(0, 9))
            db.insert_points(c, BIKE, fixes[:20])
            self.tags(c, self.seen((0, 0), self.at(0, 8)))
            self.backup(c)
            before = self.km(c, TAG, 0)[0]
            db.insert_points(c, BIKE, fixes)
            self.assertAlmostEqual(self.km(c, TAG, 0)[0], KM, delta=.05)
        self.assertLess(before, KM * .6)

    def test_a_ride_over_midnight(self):
        with db.session() as c:
            db.insert_points(c, BIKE, parked((0, 0), self.at(0, 20), 7000, 1800) + ride(OUT, start=self.at(0, 23, 57)) + parked(OFFICE, self.at(1, 1), 7000, 1800))
            self.tags(c, self.seen((0, 0), self.at(0, 21)), self.seen(OFFICE, self.at(1, 2)))
            for on in (False, True):
                self.backup(c, on)
                km, j = self.km(c, TAG, 0, 1), track.journey(c, TAG, self.at(0, 0), self.at(2, 0) - 1)
                self.assertAlmostEqual(sum(km), KM, delta=.05)
                self.assertGreater(min(km), .5)
                self.assertAlmostEqual(j["m"] / 1000, sum(km), delta=.03)


if __name__ == "__main__":
    unittest.main()
