"""
Which events may ring the phone, and which may not. Runs the real gps.poll() against a pretend
Traccar server with a pretend clock, so hours of parking take milliseconds.

    python -m unittest discover tests
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["TAGTRAIL_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db        # noqa: E402
import events    # noqa: E402
import features  # noqa: E402
import gps       # noqa: E402

BIKE = "gps:1"
HOME = (22.8178, 89.5512)
M = 1 / 111320                      # one metre of latitude
real_time = time.time


class Tracker:
    """A GT06 tracker behind Traccar. Answers STATUS# / WHERE# on the next poll."""

    def __init__(self, clock):
        self.clock, self.acc, self.source, self.volts = clock, False, "battery", 4.1
        self.online, self.answers, self.asleep = True, True, False
        self.lat, self.lon = HOME
        self.heard = clock[0]
        self.route_q, self.events_q = [], []

    def iso(self, ts):
        return time.strftime("%Y-%m-%dT%H:%M:%S.000+00:00", time.gmtime(ts))

    def devices(self):
        if self.online:
            self.heard = self.clock[0]
        return [{"id": 9, "uniqueId": "1", "name": "Bike", "status": "online" if self.online else "offline",
                 "lastUpdate": self.iso(self.heard)}]

    def fix(self, metres=0, speed=0, **attrs):
        self.route_q.append({"fixTime": self.iso(self.clock[0]), "latitude": self.lat + metres * M, "longitude": self.lon,
                             "speed": speed / 1.852, "valid": True, "attributes": {"sat": 9, **attrs}})

    def alarm(self, kind):
        self.events_q.append({"type": "alarm", "eventTime": self.iso(self.clock[0]), "attributes": {"alarm": kind}})

    def route(self, *_):
        q, self.route_q = self.route_q, []
        return q

    def alarms(self, *_):
        q, self.events_q = self.events_q, []
        return q

    def command_results(self, *_):
        q, self.replies = getattr(self, "replies", []), []
        return q

    def latest(self, *_):
        return []

    def send_command(self, _id, _type, attrs=None):
        if not (self.online and self.answers):
            return
        text = attrs["data"]
        if text == "STATUS#":
            src = "Charging:12.1V" if self.source == "bike" else f"Only battery:{self.volts:.2f}V"
            out = f"{src};GPRS:Link Up;GPS+BD:OFF;ACC:{'ON' if self.acc else 'OFF'};Defense:ON;PWRMD:2;"
        elif text == "WHERE#":
            out = f"{'Last' if self.asleep else 'Current'} position!Lat:N{self.lat:.6f},Lon:E{self.lon:.6f},Course:0,Speed:0"
        else:
            return
        self.replies = getattr(self, "replies", []) + [{"eventTime": self.iso(self.clock[0] + 2), "attributes": {"result": out}}]


class AlertCase(unittest.TestCase):
    def setUp(self):
        self.clock = [1_797_840_000.0]           # 21 Dec 2026, midday in Dhaka
        self.sent = []
        for p in (mock.patch("time.time", lambda: self.clock[0]),
                  mock.patch.object(gps, "client", lambda c: self.t),
                  mock.patch.object(events, "_where", lambda c, la, lo, pl: "here"),
                  mock.patch.object(events, "unusual_hour", lambda *a: ""),
                  mock.patch.object(events, "send_notification", self._send)):
            p.start()
            self.addCleanup(p.stop)
        sys.modules["address"] = mock.Mock(lookup_with=lambda *a: "")
        self.t = Tracker(self.clock)
        if os.path.exists(db.DB_PATH):
            os.remove(db.DB_PATH)
        db.init()
        with db.session() as c:
            db.set_settings(c, {"notify_url": "http://x/y", "traccar_enabled": "1"})
        self.t.fix()
        self.run_for(20 * 60)                    # parked at home, everything settled
        self.sent.clear()

    def _send(self, url, title, message, event=None, *a, **k):
        self.sent.append(event)
        return True

    def poll(self):
        with db.session() as c:
            gps.poll(c, self.t, on_new=lambda did, name, pts: events.handle_new_points(c, did, name, pts))

    def run_for(self, seconds, each=None, step=30):
        for _ in range(int(seconds // step)):
            self.clock[0] += step
            if each:
                each()
            self.poll()

    def stored(self):
        with db.session() as c:
            return [r["event"] for r in db.list_alerts(c)]

    # -------------------------------------------------- must stay quiet
    def test_parked_all_day(self):
        self.t.asleep = True
        self.run_for(10 * 3600, step=60)
        self.assertEqual(self.sent, [])

    def test_one_knock_is_only_listed(self):
        self.t.alarm("vibration")
        self.run_for(600)
        self.assertEqual(self.sent, [])
        self.assertIn("knock", self.stored())

    def test_stray_fix_after_gps_wakes(self):
        self.t.fix(80)
        self.run_for(30)
        self.run_for(600, lambda: self.t.fix(3))
        self.assertEqual(self.sent, [])

    def test_stray_fix_then_gps_sleeps(self):
        self.t.fix(80)
        self.t.asleep = True
        self.run_for(900)
        self.assertEqual(self.sent, [])

    def test_normal_ride_rings_once(self):
        self.t.alarm("vibration")
        self.t.acc, self.t.source = True, "bike"
        d = [0]

        def ride():
            d[0] += 250
            self.t.fix(d[0], 30)
        self.run_for(900, ride)
        self.assertEqual(self.sent, ["ignition"])

    def test_position_ignition_flag_disagrees(self):
        flag = [False]

        def flap():
            flag[0] = not flag[0]
            self.t.fix(1, ignition=flag[0])
        self.run_for(3600, flap)
        self.assertEqual(self.sent, [])

    def test_key_off_with_key_wired_power(self):
        self.t.acc, self.t.source = True, "bike"
        self.run_for(1200)
        self.sent.clear()
        self.t.acc, self.t.source = False, "battery"
        self.t.alarm("powerCut")
        self.run_for(1500)
        self.assertEqual(self.sent, [])

    def test_link_drops_between_parked_reports(self):
        with db.session() as c:
            gps.save_config(c, BIKE, int(self.clock[0]), "TIMER ACC ON:30s,ACC OFF:900s")
        for _ in range(8):
            self.t.online = False
            self.run_for(28 * 60)
            self.t.online = True
            self.run_for(60)
        self.assertEqual(self.sent, [])

    def test_backup_tag_near_sleeping_gps(self):
        self.t.asleep = True
        with db.session() as c:
            db.upsert_device(c, "tag", "Bike tag")
            db.set_settings(c, {"backup_tag": "tag"})
        for _ in range(5):
            self.run_for(3600, step=60)
            with db.session() as c:
                new = db.insert_points(c, "tag", [{"ts": int(self.clock[0]), "lat": HOME[0] + 40 * M, "lon": HOME[1], "accuracy": 30}])
                events.handle_new_points(c, "tag", "Bike tag", new)
        self.assertEqual(self.sent, [])

    def test_old_news_is_not_pushed(self):
        with db.session() as c:
            events.emit(c, BIKE, None, "parkmove", int(self.clock[0]) - 7200, "old")
        self.assertEqual(self.sent, [])
        self.assertIn("parkmove", self.stored())

    def test_google_hiccup(self):
        with db.session() as c:
            db.upsert_device(c, "a", "A")
            for i in range(40):
                self.clock[0] += 60
                features.record_check(c, False, "no answer from Google", "ab"[i % 2])
            features.record_check(c, True)
            self.assertEqual(self.sent, [])
            for i in range(70):
                self.clock[0] += 60
                features.record_check(c, False, "no answer from Google", "ab"[i % 2])
        self.assertEqual(self.sent, ["system"])

    def test_wobble_at_the_edge_of_a_place(self):
        with db.session() as c:
            db.add_place(c, "Home", HOME[0], HOME[1], 100, alert=1)
            db.set_settings(c, {"notify_prefs": '{"*": {"places": true}}'})
        self.t.fix(90)
        n = [0]

        def wobble():
            n[0] += 1
            self.t.fix(90 + 10 * (n[0] % 4))
        self.run_for(1800, wobble)
        self.assertNotIn("exit", self.sent)

    def test_no_alert_makes_a_sound(self):
        s = {"notify_sound": "{}", "loud_alarm": "0", "theft_mode": '{"until": 9999999999}'}
        for event in [*events.GROUP_OF, "panic", None]:
            silent = []
            with mock.patch.object(events, "send_notification", lambda *a, **k: silent.append(k["silent"]) or True):
                events.deliver({**s, "notify_url": "http://x/y"}, "t", "m", event)
            self.assertEqual(silent, [True], event)

    # -------------------------------------------------- must alert
    def test_pushed_away_with_engine_off(self):
        d = [0]

        def push():
            d[0] += 35
            self.t.lat = HOME[0] + d[0] * M
            self.t.fix(0, 5)
        self.t.alarm("vibration")
        self.run_for(240, push)
        self.assertIn("parkmove", self.sent)

    def test_moved_and_silent_status(self):
        """The tracker sends positions but never answers STATUS#: ring anyway after a minute."""
        self.t.answers = False
        d = [0]

        def push():
            d[0] += 35
            self.t.fix(d[0], 5)
        self.run_for(300, push)
        self.assertIn("parkmove", self.sent)

    def test_jump_then_dark(self):
        self.t.answers = False
        self.t.alarm("vibration")
        self.t.fix(120, 12)
        self.run_for(30)
        self.t.online = False
        self.run_for(420)
        self.assertIn("parkmove", self.sent)

    def test_shaken_repeatedly(self):
        for _ in range(3):
            self.t.alarm("vibration")
            self.run_for(90)
        self.assertEqual(self.sent, ["parkmove"])

    def test_engine_started(self):
        self.t.acc = True
        self.run_for(1200)
        self.assertEqual(self.sent, ["ignition"])

    def test_knock_then_silence(self):
        self.t.alarm("vibration")
        self.run_for(60)
        self.t.online = False
        self.run_for(35 * 60)
        self.assertIn("offline", self.sent)

    def test_wire_cut_while_riding(self):
        self.t.acc, self.t.source = True, "bike"
        self.run_for(1200)
        self.sent.clear()
        self.t.source = "battery"
        self.t.alarm("powerCut")
        self.run_for(1200)
        self.assertEqual(self.sent, ["alarm"])


if __name__ == "__main__":
    unittest.main()
