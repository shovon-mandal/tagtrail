"""
The labels: riding, standing, parked, moved, no signal; engine, GPS and tracker on or off. All of them come from
livestate.py, and here a pretend tracker rides, parks, loses its network and is pushed around behind the real
gps.poll(), with a pretend clock.

    python -m unittest discover tests
"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_alerts import BIKE, HOME, M, BikeCase      # noqa: E402  (sets the test database first)

import db            # noqa: E402
import events        # noqa: E402
import features      # noqa: E402
import livestate     # noqa: E402

STEP = 10            # a report every ten seconds with the engine on, and a look every ten seconds


class Live(BikeCase):
    def now(self):
        with db.session() as c:
            return livestate.look(c, BIKE)[BIKE]

    def key(self):
        return self.now()["key"]

    def glance(self):
        with db.session() as c:
            return features.glance(c, BIKE)

    def run_keys(self, seconds, each=None):
        """Let time pass, and every label that was on the screen meanwhile."""
        seen = []

        def look():
            if each:
                each()
            if not seen or seen[-1] != self.key():
                seen.append(self.key())
        self.run_for(seconds, look, STEP)
        if seen[-1] != self.key():
            seen.append(self.key())
        return seen

    def ride(self, seconds, speed=36, **attrs):
        """Rides north, one report every ten seconds."""
        def go():
            self.t.lat += speed / 3.6 * STEP * M
            self.t.fix(speed=speed, **attrs)
        return self.run_keys(seconds, go)

    def key_on(self):
        self.t.acc, self.t.source, self.t.volts = True, "bike", 14.1

    def key_off(self):
        self.t.acc, self.t.source, self.t.volts = False, "battery", 4.05
        return int(self.clock[0])


class BikeLabel(Live):
    # -------------------------------------------------- a normal day
    def test_a_normal_ride(self):
        n = self.now()
        self.assertEqual((n["key"], n["engine"], n["guard"], n["net"]["key"]), ("parked", False, True, "online"))
        start = self.clock[0]
        self.key_on()
        seen = self.ride(300)
        self.assertEqual(seen, ["parked", "checking", "riding"])          # never "moved", though the last word was "off"
        n = self.now()
        self.assertEqual((n["engine"], n["speed"], n["guard"], n["gps"]["key"]), (True, 36, False, "on"))
        self.assertAlmostEqual(n["since"], start, delta=15)
        self.assertEqual(self.glance()["line1"], "Riding, 36 km/h")
        self.assertEqual(self.run_keys(120, self.t.fix), ["riding", "idle"])         # a red light
        self.assertEqual(self.glance()["line1"], "Engine is on, standing still")
        self.assertEqual(self.ride(60), ["idle", "riding"])

    def test_the_question_is_answered_within_seconds(self):
        """The doubt at the start of a ride: STATUS# is asked at the first report that moves, not ten minutes later."""
        self.key_on()
        self.ride(40)
        self.assertEqual(self.key(), "riding")

    def test_parked_with_the_time_the_key_was_turned(self):
        for wait in (0, 90):                       # off at once, or after standing with the engine on for a while
            with self.subTest(wait=wait):
                self.key_on()
                self.ride(400)
                self.run_keys(wait + STEP, self.t.fix)
                off = self.key_off()
                seen = self.run_keys(120)
                self.assertLessEqual(set(seen), {"riding", "idle", "stopped", "parked"})
                n = self.now()
                self.assertEqual((n["key"], n["engine"], n["speed"]), ("parked", False, None))
                self.assertAlmostEqual(n["since"], off, delta=15)
                self.run_for(1800)
                self.assertEqual((self.key(), self.now()["since"]), ("parked", n["since"]))

    def test_status_is_asked_when_the_reports_stop_not_every_minute(self):
        self.key_on()
        self.ride(400)
        self.run_keys(STEP, self.t.fix)
        self.key_off()
        n = len(self.t.asked)
        self.run_for(1200, step=STEP)
        self.assertLessEqual(self.t.asked[n:].count("STATUS#"), 5)

    # -------------------------------------------------- nothing comes any more
    def test_the_signal_is_lost_on_a_ride(self):
        self.key_on()
        self.ride(300)
        self.t.online, gone = False, self.clock[0]
        keys = {}

        def note():
            keys.setdefault(self.key(), self.clock[0] - gone)
        self.run_for(3600, note, STEP)
        self.assertEqual(list(keys), ["riding", "stopped", "lost"])
        self.assertLessEqual(keys["stopped"], 90)                         # "Riding, 36 km/h" does not stay
        n = self.now()
        self.assertEqual((n["was"], n["speed"], n["guard"], n["net"]["key"], n["gps"]["key"]), ("riding", None, False, "silent", "unknown"))
        self.assertEqual((self.glance()["state"], self.glance()["line1"]), ("silent", "Last seen riding"))
        self.t.online = True                                              # a tunnel, and on it goes
        self.assertEqual(self.ride(60)[-1], "riding")

    def test_a_parked_tracker_that_goes_silent(self):
        self.t.online = False
        self.run_for(240)
        self.assertEqual((self.key(), self.now()["net"]["key"]), ("parked", "quiet"))         # normal between two reports
        self.run_for(5 * 3600)
        n = self.now()
        self.assertEqual((n["key"], n["was"], n["guard"], n["net"]["key"]), ("lost", "parked", False, "silent"))
        self.assertEqual(self.glance()["line1"], "Last seen parked")

    def test_its_own_battery_was_empty(self):
        self.t.volts = 3.6
        self.run_for(2400)
        self.t.online = False
        self.run_for(5 * 3600)
        self.assertEqual(self.now()["net"]["key"], "flat")

    def test_traccar_does_not_answer(self):
        self.clock[0] += 240
        self.assertEqual(self.key(), "parked")
        self.clock[0] += 120
        n = self.now()
        self.assertEqual((n["key"], n["was"], n["net"]["key"], n["guard"]), ("lost", "parked", "unknown", False))

    # -------------------------------------------------- moved with the engine off
    def push(self, seconds, speed=7):
        def go():
            self.t.lat += speed / 3.6 * STEP * M
            self.t.fix(speed=speed)
        return self.run_keys(seconds, go)

    def test_pushed_away(self):
        since = self.now()["since"]
        self.t.alarm("vibration")
        seen = self.push(240)
        self.assertEqual(seen[-1], "moved")
        self.assertLessEqual(set(seen), {"parked", "checking", "moved"})
        self.assertIn("parkmove", self.sent)
        self.assertEqual(self.glance()["state"], "moved")
        self.run_for(1000)                                               # it stands again: no alarm any more, but not forgotten
        n = self.now()
        self.assertEqual((n["key"], n["since"]), ("parked", since))
        self.assertGreater(n["moved_at"], self.clock[0] - 1300)

    def test_own_ride_with_watch_on_is_no_theft(self):
        with db.session() as c:
            db.set_watch(c, BIKE, True, *HOME, 150)
        self.run_for(60)
        self.key_on()
        self.assertNotIn("moved", self.ride(300))
        self.assertIn("watch", self.stored())
        self.run_keys(STEP, self.t.fix)
        self.key_off()
        self.assertNotIn("moved", self.run_keys(300))                    # parked again within fifteen minutes of the watch alert
        self.assertEqual((self.key(), self.glance()["state"]), ("parked", "parked"))

    def test_riding_without_the_phone(self):
        self.key_on()
        self.ride(120)
        with db.session() as c:
            events.emit(c, BIKE, None, "away", int(self.clock[0]), "Possible theft")
        self.assertEqual((self.key(), self.glance()["line1"]), ("away", "Riding without you, 36 km/h!"))

    # -------------------------------------------------- other trackers
    def test_rides_but_never_answers(self):
        """The last answer was "off", and it is not reachable for questions: after three minutes it is a ride."""
        with db.session() as c:
            db.set_settings(c, {"park_move_alert": "off"})
        self.t.answers = False
        self.assertEqual(self.ride(400), ["parked", "checking", "riding"])
        self.assertIsNone(self.now()["engine"])

    def test_the_engine_flag_in_every_position(self):
        """A tracker that says it with its positions and never answers STATUS#."""
        self.t.answers = False
        with db.session() as c:
            c.execute("UPDATE devices SET state=''")
            c.execute("DELETE FROM tracker_replies")
        self.t.fix(ignition=False)
        self.run_for(60)
        start = self.clock[0]
        self.assertEqual(self.ride(300, ignition=True), ["parked", "riding"])
        self.assertAlmostEqual(self.now()["since"], start, delta=STEP)
        self.run_keys(STEP, lambda: self.t.fix(ignition=False))
        n = self.now()
        self.assertEqual((n["key"], n["engine"]), ("parked", False))
        self.assertAlmostEqual(n["since"], self.clock[0], delta=2 * STEP)

    def test_a_wrong_flag_does_not_win_against_an_answer(self):
        self.key_on()
        self.ride(60)
        self.assertEqual(set(self.ride(600, ignition=False)), {"riding"})

    # -------------------------------------------------- the page
    def test_the_page_hears_of_it_when_only_time_passed(self):
        def sign():
            with db.session() as c:
                return livestate.signature(c)
        self.key_on()
        self.ride(300)
        a = sign()
        self.assertEqual(a, sign())
        self.clock[0] += 100                     # nothing new came
        self.assertNotEqual(a, sign())

    def test_every_screen_says_the_same(self):
        with db.session() as c:
            c.execute("UPDATE devices SET source='gps'")
        self.key_on()
        self.ride(300)
        self.key_off()
        self.run_for(180, step=STEP)
        with db.session() as c:
            d = next(x for x in db.list_devices(c) if x["id"] == BIKE)["now"]
            day = features.day_summary(c, BIKE)
        n = self.now()
        self.assertEqual({k: d[k] for k in ("key", "engine", "since")}, {k: n[k] for k in ("key", "engine", "since")})
        self.assertEqual((day["now"]["ignition"], day["now"]["last_off"]), (False, n["since"]))
        self.assertEqual(day["rides"][-1]["off"], n["since"])
        self.assertLess(day["now"]["last_on"], n["since"] - 200)


class GpsLabel(Live):
    def setUp(self):
        super().setUp()
        self.gps, real = "OFF", self.t.send_command          # what its answer to STATUS# says of its GPS

        def send(_id, _type, attrs=None):
            real(_id, _type, attrs)
            for r in getattr(self.t, "replies", []):
                r["attributes"]["result"] = r["attributes"]["result"].replace("GPS+BD:OFF", f"GPS+BD:{self.gps}")
        p = mock.patch.object(self.t, "send_command", send)
        p.start()
        self.addCleanup(p.stop)

    def test_asleep_when_parked(self):
        self.run_for(1200)
        self.assertEqual(self.now()["gps"]["key"], "off")
        self.t.fix()                             # asleep it repeats its last spot as if it were new
        self.run_for(30)
        self.assertEqual(self.now()["gps"]["key"], "off")

    def test_awake_after_a_knock_is_not_believed_for_long(self):
        self.gps, n = "Fixed", 0
        while self.now()["gps"]["key"] == "off" and n < 100:             # the next round of STATUS#
            self.run_for(30)
            n += 1
        self.assertEqual(self.now()["gps"]["key"], "on")
        self.gps = "OFF"
        self.run_for(420)
        self.assertEqual(self.now()["gps"]["key"], "off")                # asked again, and it said so

    def test_a_gps_that_never_sleeps(self):
        self.gps = "Fixed"
        self.run_for(4000)
        n = len(self.t.asked)
        seen = set()
        self.run_for(7200, lambda: seen.add(self.now()["gps"]["key"]))
        self.assertEqual(seen, {"on"})
        self.assertLessEqual(self.t.asked[n:].count("STATUS#"), 5)        # and it is not asked more often for it


class TagLabel(Live):
    def tag(self, *points):
        with db.session() as c:
            db.upsert_device(c, "tag1", "Keys")
            db.insert_points(c, "tag1", [{"ts": int(self.clock[0] - ago), "lat": HOME[0] + m * M, "lon": HOME[1], "alt": None, "accuracy": 20,
                                          "own_report": 0, "semantic": None} for ago, m in points])
            return livestate.look(c, "tag1")["tag1"]["key"]

    def test_tags(self):
        self.assertEqual(self.tag(), "none")
        self.assertEqual(self.tag((80000, 0)), "old")
        self.assertEqual(self.tag((7000, 0)), "seen")
        self.assertEqual(self.tag((1200, 0)), "still")
        self.assertEqual(self.tag((600, 60)), "still")
        self.assertEqual(self.tag((60, 700)), "moving")
