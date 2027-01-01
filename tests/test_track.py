"""
Distances and positions of a GPS tracker, on made-up rides whose true length is known: the measuring
(track.py), the road lengths (roads.py) and how the positions come in (gps.py).

    python -m unittest discover -s tests
"""
import datetime
import json
import math
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_alerts import BIKE, HOME, BikeCase     # noqa: E402  (first: it sets the test database)
import db        # noqa: E402
import features  # noqa: E402
import garage    # noqa: E402
import gps       # noqa: E402
import roads     # noqa: E402
import routing   # noqa: E402
import track     # noqa: E402

NORTH, EAST, SOUTH, WEST = 0, 90, 180, 270
TOWN = [(NORTH, 430), (EAST, 260), (NORTH, 310), (WEST, 570), (NORTH, 180), (WEST, 90), (SOUTH, 640),
        (EAST, 150), (SOUTH, 720), (EAST, 380), (NORTH, 240), (EAST, 510), (SOUTH, 200), (WEST, 330)]
LENGTH = sum(m for _, m in TOWN)


def spot(east, north):
    """The place so many metres east and north of home."""
    p = {"lat": HOME[0], "lon": HOME[1]}
    up, side = ({**p, k: p[k] + 0.01} for k in ("lat", "lon"))
    return {"lat": p["lat"] + north * 0.01 / track.dist(p, up), "lon": p["lon"] + east * 0.01 / track.dist(p, side)}


def ride(streets, every=10, kmh=36, start=0, first=0.0, noise=0.0, came=(0.0, 0.0)):
    """What a tracker reports on a ride through these streets [(direction, metres), ...] at a steady speed."""
    rnd, out, s, (x, y) = random.Random(7), [], first, came
    for heading, metres in streets:
        dx, dy = math.sin(math.radians(heading)), math.cos(math.radians(heading))
        while s < metres:
            at = spot(x + s * dx + rnd.gauss(0, noise), y + s * dy + rnd.gauss(0, noise))
            out.append({**at, "ts": start + len(out) * every, "speed": float(kmh), "course": float(heading),
                        "accuracy": 10.0, "extra": {"valid": True}})
            s += kmh / 3.6 * every
        s, x, y = s - metres, x + metres * dx, y + metres * dy
    out.append({**spot(x, y), "ts": start + len(out) * every, "speed": 0.0, "course": None, "accuracy": 10.0, "extra": {"valid": True}})
    return out


def parked(at, start, seconds, every, noise=5.0):
    rnd = random.Random(3)
    return [{**spot(at[0] + rnd.gauss(0, noise), at[1] + rnd.gauss(0, noise)), "ts": start + t, "speed": 0.0, "course": 0.0,
             "accuracy": 10.0, "extra": {"valid": True, "ignition": False}} for t in range(0, seconds, every)]


class Measuring(unittest.TestCase):
    def length(self, points, road=None):
        return track.metres(track.gps_path(points, road=road))

    def test_a_ride_through_town(self):
        """Every street corner counts, wherever the fixes happen to fall. (Straight lines from fix to fix
        are 4 to 9 % too short here.)"""
        for every, off in ((5, 1.0), (10, 1.5), (30, 5.0)):
            got = [self.length(ride(TOWN, every, first=k * every, noise=2)) / LENGTH * 100 for k in range(0, 10, 2)]
            self.assertAlmostEqual(sum(got) / len(got), 100, delta=off, msg=f"every {every} s: {got}")

    def test_a_straight_road_is_not_made_longer(self):
        for speed in (20, 60, 90):
            self.assertAlmostEqual(self.length(ride([(EAST, 9000)], 10, speed, noise=3)), 9000, delta=45)

    def test_parked_adds_nothing(self):
        self.assertEqual(self.length(parked((0, 0), 0, 86400, 60)), 0)

    def test_wrong_fixes_are_left_out(self):
        fixes = ride(TOWN)
        true = self.length(fixes)
        fixes[20].update(spot(2500, 1800))                              # reflections between buildings
        fixes.insert(31, {**fixes[30], **spot(-900, 400), "ts": fixes[30]["ts"] + 5, "extra": {"valid": False}})   # a mobile tower
        self.assertAlmostEqual(self.length(fixes), true, delta=25)

    def test_a_tracker_that_repeats_its_last_spot(self):
        """Without satellites some trackers send the last spot again and again, as if nothing was wrong. The ride
        between two such stretches is real, however odd the jumps to it look."""
        block = [(NORTH, 3000), (EAST, 3000), (SOUTH, 3000), (WEST, 3000)]
        for every in (10, 30):
            for valid in (True, False):
                fixes = ride(block, every)
                n = 120 // every
                for a in (180 // every, 780 // every):
                    for p in fixes[a + 1:a + n]:
                        p.update(lat=fixes[a]["lat"], lon=fixes[a]["lon"], extra={"valid": valid})
                self.assertAlmostEqual(self.length(fixes) / 12000, 1, delta=0.03, msg=f"every {every} s, {valid}")

    def test_the_last_spot_again_while_parked(self):
        """The speed of the last fix comes along with it: that is still a parked bike, and it stood there."""
        a = ride([(NORTH, 3000)])[:-1]
        stood = [{**a[-1], "ts": a[-1]["ts"] + 60 * k} for k in range(1, 90)]
        b = ride([(NORTH, 2000)], start=stood[-1]["ts"] + 30, came=(0, 3150))
        path = track.gps_path(a + stood + b)
        self.assertAlmostEqual(track.metres(path), 5150, delta=60)
        self.assertEqual([round(s["minutes"] / 10) for s in track.stops(path)], [9])

    def test_fixes_the_tracker_calls_not_valid(self):
        """With few satellites a tracker may say that of good fixes, too."""
        there_and_back = [(NORTH, 2000), (SOUTH, 2000)]
        fixes = ride([(EAST, 1000)] + there_and_back + [(EAST, 1000)])
        for p in fixes[12:48]:
            p["extra"] = {"valid": False}
        self.assertAlmostEqual(self.length(fixes), 6000, delta=60)
        for p in fixes[12:48]:                                          # guesses from the mobile towers have no speed
            p.update(spot(700, 900), speed=0.0)
        self.assertLess(self.length(fixes), 2600)

    def test_a_gps_that_has_just_woken_up(self):
        stood = parked((0, 0), 0, 7200, 900)
        fixes = ride([(NORTH, 3000)], start=7200)
        true = self.length(stood + fixes)
        for p in fixes[1:3]:
            p.update(spot(450, 100 * fixes.index(p)))
        self.assertAlmostEqual(self.length(stood + fixes), true, delta=40)

    def test_standing_and_shown_far_away_for_minutes(self):
        """The engine runs, no fix says that it moved, and then it is back at once: it never left."""
        a = ride([(NORTH, 2000)])
        stood = parked((0, 2000), a[-1]["ts"] + 10, 600, 10)
        for p in stood[20:45]:
            p.update(spot(220, 2150))
        b = ride([(NORTH, 1000)], start=stood[-1]["ts"] + 10, came=(0, 2000))
        self.assertAlmostEqual(self.length(a + stood + b), 3000, delta=30)

    def test_the_newest_fix_has_to_be_confirmed(self):
        """One report from far away is not the bike; when the next ones say the same, it is."""
        fixes, far = ride([(NORTH, 1500)])[:-1], ride([(NORTH, 600)], start=150, came=(3000, 0))
        self.assertEqual(track.good_fixes(fixes + far[:1])[-1]["ts"], fixes[-1]["ts"])
        self.assertEqual(track.good_fixes(fixes + far[:4])[-1]["ts"], far[3]["ts"])

    def test_a_traffic_jam(self):
        a = ride([(NORTH, 500)])
        jam = [{**spot(0, 500 + 7 * k), "ts": a[-1]["ts"] + 10 * (k + 1), "speed": 2.5, "course": 0.0, "accuracy": 10.0,
                "extra": {"valid": True}} for k in range(20)]
        b = ride([(NORTH, 500)], start=jam[-1]["ts"] + 10, came=(0, 633))
        self.assertAlmostEqual(self.length(a + jam + b), 1133, delta=12)

    def test_a_silent_stretch_is_filled_in(self):
        fixes = ride(TOWN)
        path = track.gps_path(fixes[:12] + fixes[26:])
        self.assertEqual([p["gap_before"] for p in path].count(True), 1)
        self.assertAlmostEqual(track.metres(path) / LENGTH, 1, delta=0.12)

    def test_stops_and_rides(self):
        """The GPS sleeps with the engine off: the stop lasts until the bike leaves again, not until its last report."""
        a = ride([(NORTH, 3000)])
        b = ride([(EAST, 2000)], start=a[-1]["ts"] + 25 * 60, came=(120, 3000))
        path = track.gps_path(a + b)
        found = track.stops(path, 60, 10)
        self.assertEqual([s["minutes"] for s in found], [25])
        self.assertAlmostEqual(track.dist(found[0], spot(0, 3000)), 0, delta=1)
        self.assertEqual([round(r["m"] / 100) for r in track.rides(path)], [30, 21])

    def test_the_road_decides_where_fixes_are_far_apart(self):
        before = ride([(NORTH, 500)])[:-1]
        after = ride([(EAST, 500)], start=before[-1]["ts"] + 95, came=(400, 960))
        corner = json.dumps([[p["lat"], p["lon"]] for p in (before[-1], spot(0, 960), spot(400, 960))])
        way = lambda metres: lambda a, b: (metres, corner) if b["ts"] == after[0]["ts"] else None      # the silence between them
        path = track.gps_path(before + after, road=way(960.0))
        self.assertAlmostEqual(track.metres(path), 400 + 960 + 500, delta=60)
        self.assertEqual([p["via"] for p in path if p["gap_before"]], [corner])
        guess = self.length(before + after)
        self.assertAlmostEqual(guess, 400 + 960 + 500, delta=180)       # from the distance and the speed
        self.assertEqual(self.length(before + after, way(2900.0)), guess)       # it did not ride at 110 km/h


class Days(BikeCase):
    """A board with three whole days behind it, still empty."""

    def setUp(self):
        super().setUp()
        self.day = datetime.date.fromtimestamp(self.clock[0]) - datetime.timedelta(days=3)
        with db.session() as c:
            c.execute("DELETE FROM points")

    def at(self, day, hour, minute=0):
        return track.midnight(self.day + datetime.timedelta(days=day)) + hour * 3600 + minute * 60


class Database(Days):
    """Whole days in the database: every screen shows the same distance."""

    def test_all_screens_agree(self):
        """Two rides a day, one of them over midnight."""
        with db.session() as c:
            for d in range(3):
                db.insert_points(c, BIKE, ride(TOWN, start=self.at(d, 9)) + ride(TOWN[:9], start=self.at(d, 23, 56), came=(60, -30)))
            window = track.journey(c, BIKE, self.at(0, 0), self.at(4, 0) - 1)
            days = [features.day_item(c, BIKE, self.day + datetime.timedelta(days=d))["km"] for d in range(4)]
            report = features.report(c, BIKE, self.day.isoformat(), (self.day + datetime.timedelta(days=3)).isoformat())
            garage.update_gps_km(c)
            stored = [r["km"] for r in c.execute("SELECT km FROM garage_km ORDER BY day")]
        self.assertAlmostEqual(window["m"] / 1000, sum(days), delta=0.03)
        self.assertAlmostEqual(report["totals"]["km"], sum(days), delta=0.05)
        self.assertAlmostEqual(sum(stored), sum(days[:3]), delta=0.05)  # (Garage adds today by itself)
        self.assertGreater(min(days[1:3]), LENGTH / 1000)               # each has its own ride and a part of the late one

    def test_late_reports_change_a_finished_day(self):
        fixes = ride(TOWN, start=self.at(0, 9))
        day = self.day
        with db.session() as c:
            db.insert_points(c, BIKE, fixes[:12] + fixes[-3:])
            before = features.day_item(c, BIKE, day)["km"]
            db.insert_points(c, BIKE, fixes)
            self.assertAlmostEqual(features.day_item(c, BIKE, day)["km"], LENGTH / 1000, delta=0.06)
        self.assertLess(before, LENGTH / 1000 * 0.8)

    def test_roads_are_looked_up_once(self):
        """Fixes half a minute apart: the road service knows the corners between them."""
        asked = []

        def service(profile, pts, bearings=None):
            asked.append(len(pts))
            legs = []
            for a, b in zip(pts, pts[1:]):                              # its roads only run north-south and east-west
                corner = {"lat": b["lat"], "lon": a["lon"]} if round(a["course"] or 0) in (NORTH, SOUTH) else {"lat": a["lat"], "lon": b["lon"]}
                legs.append({"coords": [[p["lat"], p["lon"]] for p in (a, corner, b)], "snap_a": 3.0, "snap_b": 3.0})
            return legs
        with db.session() as c:
            db.insert_points(c, BIKE, ride(TOWN, 30, start=self.at(0, 9)))
        with mock.patch.object(routing, "_osrm", service):
            for _ in range(12):
                roads.work()
            n = len(asked)
            self.assertTrue(asked)
            with db.session() as c:
                item, j = features.day_item(c, BIKE, self.day), track.journey(c, BIKE, self.at(0, 0), self.at(1, 0))
            self.assertAlmostEqual(item["km"], LENGTH / 1000, delta=0.12)
            self.assertEqual(j["missing"], [])
            self.assertTrue(any(p["via"] for p in j["path"]))
            roads.work()
            self.assertEqual(len(asked), n)

    def test_no_road_service(self):
        def dead(*_):
            raise OSError("no internet")
        with db.session() as c:
            db.insert_points(c, BIKE, ride(TOWN, 30, start=self.at(0, 9)))
        with mock.patch.object(routing, "_osrm", dead):
            for _ in range(5):
                roads.work()
        with db.session() as c:
            self.assertAlmostEqual(features.day_item(c, BIKE, self.day)["km"], LENGTH / 1000, delta=0.3)


class Acquiring(BikeCase):
    """How the positions come in from the tracker."""

    def ride_north(self, seconds, kmh=36, every=10, lost=()):
        """Rides north; no network at the seconds in `lost`: those positions are kept by the tracker."""
        kept, self.t.acc, self.t.source = [], True, "bike"
        for s in range(0, seconds, every):
            self.clock[0] += every
            self.t.lat += kmh / 3.6 * every / 110750
            self.t.online = s not in lost
            if s in lost:
                kept.append((self.clock[0], self.t.lat))
            else:
                self.t.fix(speed=kmh, course=0)
            if s % 30 == 0:
                self.poll()
        self.poll()
        return kept

    def metres(self):
        with db.session() as c:
            return track.journey(c, BIKE, int(self.clock[0]) - 7200, int(self.clock[0]) + 60)["m"]

    def shown(self):
        with db.session() as c:
            return next(x for x in db.list_devices(c) if x["id"] == BIKE)["estimate"]

    def test_positions_sent_late(self):
        start = self.t.lat
        kept = self.ride_north(600, lost=range(200, 400))
        alerts = len(self.stored())
        for ts, lat in kept:                                            # network again: it sends what it kept
            self.t.lat, now = lat, self.t.lat
            self.t.fix(speed=36, ago=self.clock[0] - ts)
            self.t.lat = now
        self.run_for(600)
        with db.session() as c:
            have = {p["ts"] for p in db.get_points(c, BIKE, 0)}
        self.assertTrue({int(ts) for ts, _ in kept} <= have)
        self.assertAlmostEqual(self.metres(), (self.t.lat - start) * 110750, delta=40)
        self.assertEqual(len(self.stored()), alerts)

    def sends(self, points):
        """Its server gets these positions only now."""
        for p in points:
            self.t.positions.append({"at": p["ts"], "fixTime": self.t.iso(p["ts"]), "latitude": p["lat"], "longitude": p["lon"],
                                     "speed": p["speed"] / 1.852, "course": p["course"], "valid": True, "attributes": {"sat": 9}})

    def km_of(self, day):
        with db.session() as c:
            return features.day_item(c, BIKE, day)["km"], c.execute("SELECT COUNT(*) FROM whole_days WHERE day=?", (day.isoformat(),)).fetchone()[0]

    def test_there_and_back_without_network(self):
        """It comes back to where it was last heard: no distance, but it was riding when it went silent."""
        self.ride_north(120)
        way = ride([(NORTH, 1500), (EAST, 20), (SOUTH, 1500), (WEST, 20)], start=int(self.clock[0]) + 10, came=(0, 1200))
        self.clock[0] = way[-1]["ts"] + 60
        self.t.fix(speed=20, course=0)
        self.poll()
        before = self.metres()
        self.sends(way)
        self.run_for(300)
        self.assertAlmostEqual(self.metres() - before, 3040, delta=60)

    def test_every_day_is_asked_for_as_a_whole(self):
        """What came in late before TagTrail looked for that, and a round trip its tracker sends only the next morning."""
        one, today = datetime.timedelta(days=1), datetime.date.fromtimestamp(self.clock[0])
        at = lambda day, hour: track.midnight(day) + hour * 3600
        loop = [(NORTH, 2000), (EAST, 20), (SOUTH, 2000), (WEST, 20)]
        with db.session() as c:                                         # as an older version leaves it
            c.execute("DELETE FROM whole_days")
            db.set_status(c, **{f"whole_wait_{BIKE}": 0})
            db.insert_points(c, BIKE, parked((0, 0), at(today - 4 * one, 8), 60, 60))
        self.sends(ride(loop, start=int(self.clock[0]) - 3000))         # this morning
        for back in (1, 3, 6):
            self.sends(ride(loop, start=at(today - back * one, 9)))
        self.run_for(600)
        for back, km in ((0, 4.04), (1, 4.04), (2, 0), (3, 4.04), (4, 0)):
            self.assertAlmostEqual(self.km_of(today - back * one)[0], km, delta=.06, msg=back)
        self.assertEqual(self.km_of(today - 6 * one), (0, 0))           # from before TagTrail knew this tracker
        alerts = len(self.stored())
        asked, route = [], self.t.route
        self.t.route = lambda i, a, b: (asked.append((datetime.date.fromtimestamp(a) - today).days) if b - a == 86399 else None) or route(i, a, b)
        self.clock[0] = at(today + one, 4)
        self.run_for(120)
        self.assertEqual(sorted(asked), [-1, 0])                        # (yesterday was not long over the first time)
        self.clock[0] = at(today + one, 9)                              # network again: first where it is, then the evening ride
        self.t.fix()
        self.poll()
        self.sends(ride(loop, start=at(today, 21)))
        self.run_for(44 * 3600, step=300)
        self.assertAlmostEqual(self.km_of(today)[0], 8.08, delta=.1)
        self.assertEqual(sorted(asked), [-1, 0, 0, 1, 1, 2])
        self.assertEqual(len(self.stored()), alerts)

    def test_a_server_that_refuses_a_whole_day(self):
        asked, route = [], self.t.route

        def picky(i, a, b):
            if b - a == 86399:
                asked.append(self.clock[0])
                raise gps.TraccarError("too much")
            return route(i, a, b)
        self.t.route = picky
        self.clock[0] = track.midnight(datetime.date.fromtimestamp(self.clock[0]) + datetime.timedelta(days=1)) + 4 * 3600
        self.run_for(3600)
        self.assertEqual(len(asked), 4)                                 # not in every round
        self.t.fix(metres=900, speed=30)
        self.run_for(60)
        with db.session() as c:                                         # and the rest goes on as usual
            self.assertIn(30, [p["speed"] for p in db.get_points(c, BIKE, 0)])

    def test_shown_where_it_was_parked(self):
        """The key is turned off 90 m after its last report: with the GPS asleep only WHERE# knows the place."""
        self.ride_north(300)
        self.t.lat += 90 / 110750
        self.t.acc, self.t.source, self.t.asleep = False, "battery", True
        self.sent.clear()
        self.run_for(180)
        self.assertAlmostEqual((self.shown()["lat"] - self.t.lat) * 110750, 0, delta=2)
        self.run_for(3 * 3600, step=60)
        self.assertAlmostEqual((self.shown()["lat"] - self.t.lat) * 110750, 0, delta=2)
        self.assertEqual([e for e in self.sent if e != "ignition"], [])     # its last metres are no theft

    def test_an_old_answer_moves_nothing(self):
        self.ride_north(300)
        at = self.t.lat
        self.t.lat, self.t.asleep = HOME[0], True                       # it still gives the spot it left from
        self.run_for(600)
        self.assertAlmostEqual((self.shown()["lat"] - at) * 110750, 0, delta=2)

    def test_the_interval_is_set_once(self):
        self.assertIn("TIMER,10,900#", self.t.asked)
        self.t.acc, self.t.source = True, "bike"
        self.t.asked.clear()
        self.run_for(3600)
        self.assertFalse(any(x.startswith("TIMER") for x in self.t.asked))
        with db.session() as c:
            gps.save_config(c, BIKE, int(self.clock[0]), "TIMER ACC ON:30s,ACC OFF:300s")     # the factory setting again
        self.run_for(3600)
        self.assertEqual([x for x in self.t.asked if x.startswith("TIMER")], ["TIMER,10,300#"])

    def test_the_owners_own_interval_stays(self):
        with db.session() as c:
            gps.send_text(c, BIKE, "TIMER,30,600#")
            self.assertEqual(gps.on_seconds(c), 30)
            self.assertIn("TIMER,30,900#", [x["text"] for x in gps.sms_catalogue(c)])
        self.run_for(1800)
        self.assertEqual([x for x in self.t.asked if x.startswith("TIMER")][-1], "TIMER,30,600#")


if __name__ == "__main__":
    unittest.main()
