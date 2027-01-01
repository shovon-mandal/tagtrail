"""
Which events may ring the phone, and which may not. Runs the real gps.poll() against a pretend
Traccar server with a pretend clock, so hours of parking take milliseconds.

    python -m unittest discover tests
"""
import json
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

REAL_SEND = events.send_notification      # setUp replaces it

BIKE = "gps:1"
HOME = (22.8178, 89.5512)
M = 1 / 111320                      # one metre of latitude
real_time = time.time


class Tracker:
    """A GT06 tracker behind Traccar. Answers STATUS# / WHERE# on the next poll."""

    def __init__(self, clock):
        self.armed, self.commands = True, []
        self.clock, self.acc, self.source, self.volts = clock, False, "battery", 4.1
        self.online, self.answers, self.asleep, self.asked = True, True, False, []
        self.lat, self.lon = HOME
        self.heard = clock[0]
        self.positions, self.events_q = [], []

    def iso(self, ts):
        return time.strftime("%Y-%m-%dT%H:%M:%S.000+00:00", time.gmtime(ts))

    def devices(self):
        if self.online:
            self.heard = self.clock[0]
        return [{"id": 9, "uniqueId": "1", "name": "Bike", "status": "online" if self.online else "offline",
                 "lastUpdate": self.iso(self.heard)}]

    def fix(self, metres=0, speed=0, ago=0, **attrs):
        """A position it has sent. `ago` seconds old: kept while there was no network, sent only now."""
        ts = self.clock[0] - ago
        self.positions.append({"at": int(ts), "fixTime": self.iso(ts), "latitude": self.lat + metres * M, "longitude": self.lon,
                               "speed": speed / 1.852, "valid": True, "attributes": {"sat": 9, **attrs}})

    def alarm(self, kind):
        self.events_q.append({"type": "alarm", "eventTime": self.iso(self.clock[0]), "attributes": {"alarm": kind}})

    def route(self, _id, since, until):
        return [p for p in self.positions if since <= p["at"] <= until]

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
        self.commands.append((self.clock[0], text))
        self.asked.append(text)
        if text == "STATUS#":
            src = "Charging:12.1V" if self.source == "bike" else f"Only battery:{self.volts:.2f}V"
            out = f"{src};GPRS:Link Up;GPS+BD:OFF;ACC:{'ON' if self.acc else 'OFF'};Defense:{'ON' if self.armed else 'OFF'};PWRMD:2;"
        elif text == "WHERE#":
            out = f"{'Last' if self.asleep else 'Current'} position!Lat:N{self.lat:.6f},Lon:E{self.lon:.6f},Course:0,Speed:0"
        elif text.startswith("TIMER,"):
            out = "TIMER_OK"
        else:
            return
        self.replies = getattr(self, "replies", []) + [{"eventTime": self.iso(self.clock[0] + 2), "attributes": {"result": out}}]


class BikeCase(unittest.TestCase):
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


class AlertCase(BikeCase):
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
        with db.session() as c:                  # and the card does not say "80 m from the parked spot" for hours
            self.assertEqual(db._security(c, BIKE)["away_m"], 0)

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

    def silent(self, event, **settings):
        got = []
        with mock.patch.object(events, "send_notification", lambda *a, **k: got.append(k["silent"]) or True):
            events.deliver({"notify_url": "http://x/y", **settings}, "t", "m", event)
        return got[0]

    def test_no_alert_makes_a_sound(self):
        for event in [*events.GROUP_OF, "panic", None]:
            self.assertTrue(self.silent(event, theft_mode='{"until": 9999999999}'), event)

    def test_theft_sound_is_only_for_theft(self):
        loud = {e for e in [*events.GROUP_OF, "panic", None] if not self.silent(e, theft_sound="1")}
        self.assertEqual(loud, {"watch", "watchmove", "parkmove", "move", "ignition", "away", "unusual"})
        self.assertEqual({events.priority_for(e, False) for e in loud} - {"high", "default"}, set())

    def test_quiet_hours(self):
        sent = {}

        class Answer:
            def read(self):
                return b""

        def post(req, timeout=0):
            sent.update({k.lower(): v for k, v in req.header_items()})
            return Answer()
        with mock.patch.object(events.urllib.request, "urlopen", post):
            REAL_SEND("http://x/y", "t", "m", "enter", quiet=True, silent=True)
            self.assertEqual((sent["priority"], "tt_vibrate" in sent["tags"]), ("min", False))     # no buzz at night
            REAL_SEND("http://x/y", "t", "m", "parkmove", quiet=True, silent=True)
            self.assertEqual((sent["priority"], "tt_vibrate" in sent["tags"]), ("low", True))      # theft still vibrates

    def test_no_sound_when_the_owner_starts_the_bike(self):
        import json
        s = {"my_phone": ""}
        with db.session() as c:
            for metres_north, age, expected in ((20, 60, True), (900, 60, False), (20, 3600, False)):
                db.set_status(c, me_loc=json.dumps({"lat": 22.8 + metres_north / 111000, "lon": 89.5, "ts": time.time() - age, "acc": 15}))
                self.assertEqual(events.owner_is_at(c, s, 22.8, 89.5), expected)
            self.assertFalse(events.owner_is_at(c, s, None, None))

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

    def test_watch_remembers_when_it_left(self):
        with db.session() as c:
            db.set_watch(c, BIKE, True, *HOME, 150)
        self.run_for(300, each=self.t.fix)
        left = self.clock[0]
        self.run_for(120, each=lambda: self.t.fix(metres=400, speed=20))
        with db.session() as c:
            at = db.get_device(c, BIKE)["watch_alerted"]
        self.assertTrue(left < at <= left + 60, at - left)
        self.run_for(600, each=lambda: self.t.fix(metres=400))          # the first time stays
        with db.session() as c:
            self.assertEqual(db.get_device(c, BIKE)["watch_alerted"], at)
            features.arm_watch(c, BIKE)                                 # "Watch from here"
            d = db.get_device(c, BIKE)
        self.assertEqual((d["watch_on"], d["watch_alerted"]), (1, 0))
        self.assertGreater(d["watch_lat"], HOME[0] + 300 * M)
        self.assertIn("watch", self.sent)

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


class TheftGaps(BikeCase):
    """What used to pass without a word: a bike started without its owner, a tracker pulled out after a
    theft alert, and a guard that is blind because Traccar is down."""

    def phone(self, metres, acc=20):
        with db.session() as c:
            db.set_status(c, me_loc=json.dumps({"lat": HOME[0] + metres * M, "lon": HOME[1], "ts": int(self.clock[0]), "acc": acc}))
            events.phone_located(c)

    def start_engine(self):
        """Key on, and the first fix of the ride."""
        self.t.acc, self.t.source = True, "bike"
        self.t.alarm("vibration")
        self.run_for(60, lambda: self.t.fix(5))
        self.assertEqual(self.sent, ["ignition"])

    def test_started_while_the_phone_is_far(self):
        self.start_engine()
        self.phone(4000)
        self.assertEqual(self.sent, ["ignition", "away"])
        d = [0]

        def ride():                               # and it is not told a second time on the road
            d[0] += 300
            self.t.fix(d[0], 36)
            self.phone(-4000)
        self.run_for(600, ride)
        self.assertEqual(self.sent, ["ignition", "away"])

    def test_phone_position_before_the_first_fix(self):
        self.t.asleep = True
        self.t.acc, self.t.source = True, "bike"
        self.t.alarm("vibration")
        self.run_for(60)
        self.phone(4000)
        self.assertNotIn("away", self.sent)      # the parked spot is old: no guess from it
        self.t.fix(5)
        self.run_for(30)
        self.assertEqual(self.sent, ["ignition", "away"])

    def test_owner_rides_off(self):
        self.start_engine()
        self.phone(10)
        d = [0]

        def ride():
            d[0] += 300
            self.t.fix(d[0], 36)
            self.phone(d[0] + 150)
        self.run_for(1200, ride)
        self.assertEqual(self.sent, ["ignition"])

    def test_rough_or_unlocated_phone_is_no_proof(self):
        self.start_engine()
        self.phone(4000, acc=1500)
        self.assertEqual(self.sent, ["ignition"])

    def park(self, armed):
        """A ride that ends now: key off, on its own cell, the shock alarm not armed yet."""
        self.t.acc, self.t.source = True, "bike"
        self.run_for(1200)
        self.t.acc, self.t.source, self.t.armed = False, "battery", False
        self.run_for(660)          # the ordinary STATUS# round sees the key off
        self.t.armed = armed
        self.t.commands.clear()
        self.parked = self.clock[0]

    def asked(self, text):
        return [round((t - self.parked) / 60) for t, x in self.t.commands if x == text]

    def test_arms_itself(self):
        self.park(armed=True)
        self.run_for(3 * 3600)
        self.assertLessEqual(self.asked("STATUS#")[0], 5)      # known soon, not after half an hour
        self.assertLess(len(self.asked("STATUS#")), 9)         # and then the battery is left alone
        self.assertEqual(self.asked("DEFENSE,1#"), [])

    def test_never_armed_is_tried_three_times(self):
        self.park(armed=False)
        self.run_for(3 * 3600)
        tries = self.asked("DEFENSE,1#")
        self.assertEqual(len(tries), 3)
        self.assertLessEqual(tries[0], 15)
        self.assertLess(len(self.asked("STATUS#")), 16)
        self.assertEqual(self.stored().count("alarminfo"), 1)

    def push(self, phone, minutes=8, pace=35):
        """The parked bike is pushed away, engine off. `phone(metres of the bike)` = metres of the phone, or None."""
        d = [0]

        def step():
            d[0] += pace
            self.t.fix(d[0], 4)
            at = phone(d[0])
            if at is not None:
                self.phone(at)
        self.t.alarm("vibration")
        self.run_for(minutes * 60, step)
        return self.sent.count("parkmove")

    def test_owner_pushes_the_bike(self):
        self.assertLessEqual(self.push(lambda d: d + 5), 1)      # at most the first, before the phone has moved too
        self.assertEqual(self.stored().count("parkmine"), 1)

    def test_thief_pushes_while_the_phone_lies_at_home(self):
        self.assertGreaterEqual(self.push(lambda d: 0), 3)
        self.assertNotIn("parkmine", self.stored())

    def test_thief_pushes_it_past_the_owner(self):
        self.assertGreaterEqual(self.push(lambda d: 200), 3)

    def test_owner_walks_somewhere_else(self):
        self.assertGreaterEqual(self.push(lambda d: -d), 3)

    def test_silent_or_rough_phone_proves_nothing(self):
        self.assertGreaterEqual(self.push(lambda d: None), 3)
        self.sent.clear()
        with mock.patch.object(self, "phone", lambda at: TheftGaps.phone(self, at, acc=90)):
            self.assertGreaterEqual(self.push(lambda d: d), 2)

    def test_theft_mode_always_tells(self):
        with db.session() as c:
            db.set_settings(c, {"theft_mode": json.dumps({"device": BIKE, "until": self.clock[0] + 7200})})
        self.assertGreaterEqual(self.push(lambda d: d), 3)

    def test_the_owners_list_is_on_and_the_rest_is_off(self):
        """An installation with its own mix of switches gets the important kinds, and only those, once."""
        with db.session() as c:
            c.execute("DELETE FROM settings WHERE key='notify_defaults_v5'")
            db.set_settings(c, {"notify_prefs": '{"*": {"places": true, "care": false}, "gps:1": {"tripstart": true, "theft": false}}',
                                "ignition_alert": "0", "park_move_alert": "off"})
            db.update_device(c, BIKE, notify=False)
        db.init()
        with db.session() as c:
            s = db.get_settings(c)
            on = {g for g in events.GROUPS if events.group_on(s, BIKE, g)}
            self.assertEqual(on, {"theft", "engine", "away", "unusual", "alarm", "offline", "care", "fuel", "system"})
            self.assertEqual((s["ignition_alert"], s["park_move_alert"]), ("1", "loud"))
            self.assertTrue(db.device_notifies(c, BIKE))
            db.set_settings(c, {"notify_prefs": '{"*": {"places": true}}'})
        db.init()                                 # a choice made after that stays
        with db.session() as c:
            self.assertTrue(events.group_on(db.get_settings(c), BIKE, "places"))

    def test_the_page_and_the_board_have_the_same_defaults(self):
        import re
        page = open(os.path.join(os.path.dirname(db.__file__), "static", "index.html"), encoding="utf-8").read()
        rows = re.findall(r"^  (\w+): +\[.*, (true|false)\],$", page.split("const NGROUPS = {")[1].split("\n};")[0], re.M)
        self.assertEqual({k for k, _ in rows}, set(events.GROUPS))
        self.assertEqual({k for k, v in rows if v == "true"}, events.DEFAULT_ON)

    def test_tracker_battery_nearly_empty(self):
        self.t.volts = 3.55
        self.run_for(3 * 3600)
        self.assertEqual(self.sent.count("celllow"), 1)

    def test_switched_off(self):
        with db.session() as c:
            db.set_settings(c, {"away_alert": "0"})
        self.start_engine()
        self.phone(4000)
        self.assertEqual(self.sent, ["ignition"])

    def test_tracker_pulled_out_after_a_theft_alert(self):
        self.start_engine()
        self.phone(4000)
        self.t.online = False
        self.run_for(13 * 60)
        self.assertEqual(self.sent, ["ignition", "away", "offline"])

    def test_no_signal_on_an_own_ride_stays_quiet(self):
        self.start_engine()
        self.phone(10)
        self.t.online = False
        self.run_for(3600)
        self.assertEqual(self.sent, ["ignition"])

    def test_traccar_down(self):
        def rounds(minutes, error):
            for _ in range(minutes):
                self.clock[0] += 60
                with db.session() as c:
                    features.guard_blind(c, error)
        rounds(20, "timed out")
        rounds(5, "")
        self.assertEqual(self.sent, [])          # a short break is not worth a ring
        rounds(90, "timed out")
        self.assertEqual(self.sent, ["system"])
        rounds(5, "")
        self.assertEqual(self.sent, ["system", "system"])

    def test_guard_state_for_the_phone(self):
        with db.session() as c:
            db.set_status(c, gps_last_run=int(self.clock[0]))
            self.assertTrue(features.guard_state(c)["ok"])
            self.clock[0] += 1200
            self.assertFalse(features.guard_state(c)["ok"])

    def test_the_app_is_asked_when_the_bike_is_started_or_moved(self):
        tags = {}

        def post(req, timeout=0):
            tags[ev] = dict(req.header_items())["Tags"]
            return mock.Mock(read=lambda: b"")
        with mock.patch.object(events.urllib.request, "urlopen", post):
            for ev in ("ignition", "unusual", "parkmove", "system"):
                REAL_SEND("http://x/y", "t", "m", ev, silent=True)
        self.assertEqual({e for e, t in tags.items() if "tt_where" in t}, {"ignition", "unusual", "parkmove"})
        self.assertTrue(all("tt_vibrate" in t for t in tags.values()))


class AppAlertAddresses(unittest.TestCase):
    """/api/notify/app: the phone app must hear every address deliver() may send to."""

    def ask(self, **settings):
        import server
        base = {"notify_url": "", "notify_token": "", "notify_public": "", "notify_url2": "", "notify_token2": "", "notify_backup": "1"}
        db.init()
        with db.session() as c:
            db.set_settings(c, base | settings)
        r = server.app.test_client().get("/api/notify/app")
        return r.status_code, r.get_json()

    def test_own_server_and_backup(self):
        code, j = self.ask(notify_url="http://127.0.0.1:2586/tagtrail-a", notify_token="tk_1",
                           notify_public="https://b.ts.net:8443/tagtrail-a", notify_url2="https://ntfy.sh/tagtrail-b")
        self.assertEqual(code, 200)
        self.assertEqual(j["sources"], [{"server": "https://b.ts.net:8443", "topic": "tagtrail-a", "token": "tk_1"},
                                        {"server": "https://ntfy.sh", "topic": "tagtrail-b", "token": ""}])
        self.assertEqual((j["server"], j["topic"], j["token"]), ("https://b.ts.net:8443", "tagtrail-a", "tk_1"))   # app 1.10

    def test_backup_switched_off(self):
        _, j = self.ask(notify_token="tk_1", notify_public="https://b.ts.net:8443/t", notify_url2="https://ntfy.sh/x", notify_backup="0")
        self.assertEqual(len(j["sources"]), 1)

    def test_only_ntfy_sh(self):
        code, j = self.ask(notify_url="https://ntfy.sh/tagtrail-c")
        self.assertEqual((code, j["sources"]), (200, [{"server": "https://ntfy.sh", "topic": "tagtrail-c", "token": ""}]))

    def test_nothing_or_a_webhook(self):
        self.assertEqual(self.ask()[0], 400)
        self.assertEqual(self.ask(notify_url="https://example.com/hook")[0], 400)

class PositionCase(BikeCase):
    """Where the app says the bike is, and so how far away."""

    def off_by(self):
        with db.session() as c:
            d = next(x for x in db.list_devices(c) if x["id"] == BIKE)
        return (d["estimate"]["lat"] - HOME[0]) / M

    def test_just_ridden_is_not_pulled_back_along_the_road(self):
        for m in (100, 200, 300):
            self.clock[0] += 10
            self.t.lat = HOME[0] + m * M
            self.t.fix(speed=30)
            self.run_for(30)
        self.assertAlmostEqual(self.off_by(), 300, delta=1)

    def test_connection_is_kept_up_to_date(self):
        def dev():
            with db.session() as c:
                return next(x for x in db.list_devices(c) if x["id"] == BIKE)
        self.run_for(60)
        d = dev()
        self.assertEqual((d["gps_status"], d["net_checked"], d["gps_heard"]), ("online", int(self.clock[0]), int(self.clock[0])))
        self.t.online, went = False, int(self.clock[0])
        self.run_for(600)
        d = dev()
        self.assertEqual((d["gps_status"], d["net_checked"], d["gps_heard"]), ("offline", int(self.clock[0]), went))

    def test_the_path_ends_where_the_bike_is(self):
        import track
        for m in range(0, 601, 60):
            self.t.fix(m, speed=8)
            self.run_for(30)
        with db.session() as c:
            j = track.journey(c, BIKE, 0, int(self.clock[0]))
        self.assertAlmostEqual((j["path"][-1]["lat"] - HOME[0]) / M, 600, delta=1)
        self.assertAlmostEqual(j["m"], 600, delta=10)
        self.assertEqual([p["ts"] for p in j["path"]], sorted(p["ts"] for p in j["path"]))

    def test_tower_guess_is_ignored_and_a_long_park_keeps_its_fix(self):
        self.t.lat += 300 * M
        self.t.fix()
        self.run_for(30)
        self.t.answers = False
        self.t.fix(400)
        self.t.positions[-1]["valid"] = False
        self.run_for(30)
        self.assertAlmostEqual(self.off_by(), 300, delta=1)
        self.t.online = False
        self.clock[0] += 10 * 3600
        self.assertAlmostEqual(self.off_by(), 300, delta=1)


if __name__ == "__main__":
    unittest.main()
