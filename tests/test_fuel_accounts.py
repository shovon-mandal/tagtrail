"""Km to the next refuel (garage.fuel_range) and extra Google accounts (accounts.py).
Run:  python3 -m unittest tests.test_fuel_accounts"""
import datetime
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import accounts
import db
import garage

LOGIN = {"aas_token": "aas_et/x", "username": "Second@Gmail.com", "owner_key": "00"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = db.DB_PATH, accounts.DIR
        db.DB_PATH = os.path.join(self.tmp.name, "t.db")
        accounts.DIR = os.path.join(self.tmp.name, "accounts")
        db.init()

    def tearDown(self):
        db.DB_PATH, accounts.DIR = self.old
        self.tmp.cleanup()


class Fuel(Base):
    def fill(self, c, days, odo, litres, **kw):
        d = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        garage.add_entry(c, {"date": d, "cats": ["Fuel"], "odo": odo, "litres": litres, "cost": (litres or 5) * 120, **kw})

    def range(self, c, now):
        garage.add_entry(c, {"date": datetime.date.today().isoformat(), "cats": ["Others"], "odo": now})
        return garage.summary(c)["fuel"]["range"]

    def test_no_fuel_yet(self):
        with db.session() as c:
            self.assertIsNone(garage.summary(c)["fuel"]["range"])

    def test_km_since_and_km_left(self):
        with db.session() as c:
            for days, odo in ((30, 1000), (20, 1400), (10, 1800)):
                self.fill(c, days, odo, 10)                       # 40 km/L, 400 km a fill
            r = self.range(c, 1900)
        self.assertEqual((r["kmpl"], r["used_km"], r["left_km"], r["next_odo"], r["status"], r["pct"]),
                         (40.0, 100, 300, 2200, "ok", 54))

    def test_status_soon_due_and_past(self):
        for now, status, left in ((2165, "soon", 35), (2195, "soon", 5), (2260, "due", -60)):
            with self.subTest(now=now):
                self.tearDown()
                self.setUp()
                with db.session() as c:
                    self.fill(c, 20, 1400, 10)
                    self.fill(c, 10, 1800, 10)
                    r = self.range(c, now)
                self.assertEqual((r["status"], r["left_km"]), (status, left))

    def test_a_top_up_keeps_what_was_left(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1400), (20, 1800)):
                self.fill(c, days, odo, 10)
            self.fill(c, 5, 1900, 2)                              # after 100 km only 2 L more
            r = self.range(c, 1900)
        self.assertEqual((r["carried_l"], r["kmpl"]), (7.5, 40.0))
        self.assertEqual(r["left_km"], 380)

    def test_any_amount_each_time(self):
        """Random fills of 1-12 L, at reserve (his habit) or anywhere above it: the km left stays close to the truth."""
        import random
        for low, half, most in ((.9, 20, 50), (.3, 65, 230)):
            rnd, off = random.Random(3), []
            for _ in range(300):
                level, odo, log = 0.0, 1000, []                       # litres above reserve
                for i in range(12):
                    burn = rnd.uniform(low, 1) * level
                    odo += round(burn * 42 * rnd.uniform(.95, 1.05))
                    level -= burn
                    put = round(rnd.uniform(1, min(12, 13.8 - level)), 2)
                    log.append({"id": i, "cats": ["Fuel"], "date": f"2026-01-{i + 1:02d}", "at": i, "odo": odo,
                                "litres": put, "full": 0, "cost": 0, "rate": None})
                    level += put
                with db.session() as c:
                    r = garage.fuel_range(c, log, {"now": odo, "has_gps": False})
                off.append(r["left_km"] - level * 42)
            off.sort(key=abs)
            print(f"refuels with {low}+ of the fuel used: half within {abs(off[150]):.0f} km, 90% within {abs(off[270]):.0f} km")
            self.assertLess(abs(off[150]), half)
            self.assertLess(abs(off[270]), most)

    def test_a_forgotten_refuel_does_not_spoil_it(self):
        with db.session() as c:
            for days, odo in ((60, 1000), (50, 1550), (40, 2100), (20, 3200), (10, 3750)):      # one at 2650 not written
                self.fill(c, days, odo, 13.75)
            r = self.range(c, 3850)
        self.assertEqual((r["kmpl"], r["left_km"]), (40.0, 452))

    def test_mixed_life(self):
        """Full tanks, part refuels and riding into reserve, all at random."""
        import random
        rnd, off = random.Random(4), []
        for _ in range(300):
            tank, odo, log = 16.0, 1000, [{"id": 99, "cats": ["Fuel"], "date": "2026-01-01", "at": 0, "odo": 1000, "litres": 14, "full": 1, "cost": 0, "rate": None}]
            for i in range(14):
                burn = tank - rnd.uniform(.4, 3.5) if tank > 4 else tank * rnd.uniform(.3, .8)
                odo += round(burn * 42 * rnd.uniform(.94, 1.06))
                tank -= burn
                put = 16 - tank if rnd.random() < .5 else rnd.uniform(1.6, 6)
                tank += put
                log.append({"id": i, "cats": ["Fuel"], "date": f"2026-01-{i + 2:02d}", "at": i + 1, "odo": odo, "litres": round(put, 2),
                            "full": int(tank > 15.9), "cost": 0, "rate": None})
            with db.session() as c:
                r = garage.fuel_range(c, log, {"now": odo, "has_gps": False})
            off.append(r["total_km"] - (tank - 2.2) * 42)
        off.sort(key=abs)
        print(f"mixed life: half within {abs(off[150]):.0f} km, 90% within {abs(off[270]):.0f} km")
        self.assertLess(abs(off[270]), 60)

    def test_reserve_by_itself_and_by_button(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            r = self.range(c, 2700)                               # 50 km past what the fuel does
            self.assertEqual((r["reserve"]["on"], r["reserve"]["manual"], r["reserve"]["used_km"], r["reserve"]["left_km"]), (True, False, 48, 40))
            garage.set_reserve(c, False)                          # "not on reserve"
            r = garage.summary(c)["fuel"]["range"]
            self.assertEqual((r["reserve"]["on"], r["left_km"]), (False, 0))
            garage.set_reserve(c, True)
            r = garage.summary(c)["fuel"]["range"]
            self.assertEqual((r["reserve"]["manual"], r["reserve"]["used_km"], r["reserve"]["left_km"]), (True, 0, 88))
            time.sleep(1.1)
            garage.add_entry(c, {"date": datetime.date.today().isoformat(), "cats": ["Fuel"], "odo": 2700, "litres": 5})
            r = garage.summary(c)["fuel"]["range"]                # a refuel ends the reserve by itself
            self.assertFalse(r["reserve"]["on"])
            self.assertEqual(r["left_km"], 200)

    def test_refuel_reminder(self):
        """Once when reserve is near, once when it is reached, and not again until the next refuel."""
        from unittest import mock
        with db.session() as c, mock.patch.object(garage, "gps_device", lambda c: "gps:1"), \
                mock.patch.object(garage, "_km_since", lambda *a: (0.0, 0.0, 0.0)):
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            now, said = [2100], []
            real = garage.odometer
            with mock.patch.object(garage, "odometer", lambda c: {**real(c), "now": now[0]}):
                for km in (2100, 2500, 2625, 2630, 2660, 2700, 2720):
                    now[0] = km
                    said.append(garage.fuel_check(c, force=True))
                self.assertEqual(said, [None, None, "soon", None, "due", None, None])
                self.fill(c, 0, 2720, 13.75)
                self.assertIsNone(garage.fuel_check(c, force=True))
                now[0] = 3260
                self.assertEqual(garage.fuel_check(c, force=True), "soon")
                garage.set_reserve(c, True)                       # the owner pressed Reserve: they know
                self.assertIsNone(garage.fuel_check(c, force=True))
            texts = [a["message"] for a in db.list_alerts(c) if a["event"] == "fuel"]
        self.assertEqual(len(texts), 3)
        self.assertIn("on reserve now", texts[1])

    def test_his_example_600_km_and_14_2_litres(self):
        """Full, 600 km with a part of it on reserve, full again with 14.2 L: 600 / 14.2, and the tank is full."""
        with db.session() as c:
            self.fill(c, 20, 1000, 14)
            self.fill(c, 5, 1600, 14.2)
            r = self.range(c, 1600)
        self.assertEqual((r["kmpl"], r["fills"][0]["km"], r["fills"][0]["l"], r["full"]), (42.3, 600, 14.2, True))
        self.assertEqual(r["left_km"], round(13.8 * 600 / 14.2))

    def test_mileage_is_the_last_tank_and_the_average_is_everything(self):
        with db.session() as c:
            for days, odo, l in ((40, 1000, 14), (30, 1600, 15), (20, 2230, 14)):          # 40, then 45
                self.fill(c, days, odo, l)
            r = self.range(c, 2230)
        self.assertEqual(r["kmpl"], 45.0)
        self.assertEqual((r["avg"]["km"], r["avg"]["l"], r["avg"]["kmpl"], r["avg"]["all_l"], r["avg"]["n"]), (1230, 29, 42.4, 43, 3))

    def test_500_taka_between_two_full_tanks(self):
        with db.session() as c:
            self.fill(c, 30, 1000, 14)
            self.fill(c, 20, 1600, 15)                                                   # 40 km/L
            garage.add_entry(c, {"date": (datetime.date.today() - datetime.timedelta(days=9)).isoformat(), "cats": ["Fuel"],
                                 "odo": 2160, "cost": 500, "rate": 125})                 # 4 L in, 2 L were left
            r = self.range(c, 2160)
            self.assertEqual((r["kmpl"], r["fills"][0]["approx"], r["fills"][0]["full"], r["left_km"]), (40.0, 40.0, False, 152))
            self.fill(c, 0, 2240, 12, full=True)                                         # 640 km on 4 + 12 L
            f = garage.summary(c)["fuel"]["range"]["fills"][0]
        self.assertEqual((f["km"], f["l"], f["kmpl"]), (640, 16.0, 40.0))

    def test_200_taka_deep_in_reserve_stays_on_reserve(self):
        with db.session() as c:
            self.fill(c, 30, 1000, 14)
            self.fill(c, 20, 1600, 15)
            self.fill(c, 0, 2220, 1.5)                                                   # 0.5 L were left: 2 L now
            r = garage.summary(c)["fuel"]["range"]
        self.assertEqual((r["reserve"]["on"], r["reserve"]["left_km"], r["reserve"]["since_odo"]), (True, 80, None))

    def test_14_litres_is_a_full_tank_even_unmarked(self):
        with db.session() as c:
            self.fill(c, 30, 1000, 8, full=True)
            self.fill(c, 20, 1320, 8, full=True)
            self.fill(c, 10, 1880, 14.2)
            r = self.range(c, 1880)
        self.assertEqual((r["full"], r["kmpl"], r["fills"][0]["km"]), (True, 39.4, 560))

    def test_reading_the_old_sheet_notes(self):
        rows = ["Timestamp,Date,Purpose,Cost,Odometer-Total (KM),Note,Uploads,Rate in Taka (Per Liter),Next Servicing Date"]
        for i, x in enumerate(("1/5/2024,Fuel,1300,1000,Pump 10.0,,,", "1/15/2024,Fuel,650,1500,Pump 5L,,,",
                               "2/1/2024,Fuel,1560,2000,12.0L pump,,,", "3/1/2024,Fuel,2600,2600,Pump 14.5,,,",
                               "3/15/2024,Fuel,1040,3100,Pump Full-8.0L,,,", "4/6/2024,Anned Fuel,50,3110,1st booster 50 taka,,,",
                               "9/21/2026,Fuel,1000,9500,Not full,,125,", "5/28/2026,Fuel,2800,9000,M 9L + 14.29,,140,")):
            rows.append(f"{x.split(',')[0]} 18:{i:02d}:07,{x}")
        with db.session() as c:
            garage.import_rows(c, "x.csv", "\n".join(rows).encode())
            got = {e["odo"]: (e["litres"], e["full"], e["no_full"]) for e in garage.list_log(c) if "Fuel" in e["cats"]}
        self.assertEqual({k: v[0] for k, v in got.items()},
                         {1000: 10.0, 1500: 5.0, 2000: 12.0, 2600: 20.0, 3100: 8.0, 9500: 8.0, 9000: 20.0})
        self.assertEqual((got[3100][1], got[9500][1:]), (1, (0, True)))

    def press(self, c, days, odo):
        c.execute("INSERT INTO garage_reserve(at, odo, is_on) VALUES (?,?,1)", (int(time.time() - days * 86400), odo))

    def test_the_reserve_button_never_changes_the_mileage(self):
        """640 km with reserve, 15 L to full: 42.7, whether reserve was pressed early, late or not at all."""
        for pressed in (None, 1300, 1500, 1590, 1639):
            self.tearDown()
            self.setUp()
            with db.session() as c:
                self.fill(c, 60, 400, 14)
                self.fill(c, 40, 1000, 14.2)
                self.fill(c, 10, 1640, 15)
                if pressed:
                    self.press(c, 12, pressed)
                r = self.range(c, 1640)
            self.assertEqual((r["kmpl"], r["fills"][0]["km"], r["fills"][0]["l"], r["avg"]["kmpl"]), (42.7, 640, 15, 42.5), pressed)

    def test_the_tank_is_learnt(self):
        with db.session() as c:
            for i in range(5):                                       # goes on reserve after 14.5 L at 40 km/L
                self.fill(c, 90 - 15 * i, 1000 + 600 * i, 15)
            self.assertEqual(self.range(c, 3400)["tank_l"], 13.8)
            self.press(c, 88, 1580)
            r = garage.summary(c)["fuel"]["range"]
            self.assertEqual((r["tank_l"], r["tank_presses"]), (14.2, 1))              # one press: half way
            self.press(c, 70, 2180)
            self.press(c, 50, 2700)                                  # pressed far too early once
            r = garage.summary(c)["fuel"]["range"]
            self.assertEqual((r["tank_l"], r["tank_presses"], r["total_km"], r["kmpl"]), (14.5, 3, 580, 40.0))
            self.fill(c, 0, 4050, 17.2)                              # more than it was thought to hold
            self.assertEqual(garage.summary(c)["fuel"]["range"]["tank_l"], 15.0)
            db.set_settings(c, {"tank_l": "13"})
            self.assertEqual(garage.summary(c)["fuel"]["range"]["tank_l"], 13)

    def test_a_wrong_full_mark_is_not_believed(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1560), (20, 2120)):
                self.fill(c, days, odo, 14)
            self.fill(c, 5, 2680, 4, full=True)                                          # 560 km cannot be 4 L
            r = self.range(c, 2680)
        self.assertEqual((r["kmpl"], r["fills"][0]["full"]), (40.0, False))

    def test_everything_can_be_corrected(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            r = self.range(c, 2700)
            self.assertRaises(ValueError, garage.set_reserve, c, True, 900)
            garage.set_reserve(c, True, 2680)
            r = garage.summary(c)["fuel"]
            self.assertEqual((r["range"]["reserve"]["since_odo"], r["range"]["reserve"]["used_km"]), (2680, 20))
            self.assertEqual([(x["km"], x["kmpl"]) for x in r["range"]["fills"]], [(550, 40.0), (550, 40.0), (None, None)])
            db.set_settings(c, {"fuel_kmpl": "45"})
            r = garage.summary(c)["fuel"]["range"]
            self.assertEqual((r["kmpl"], r["kmpl_own"], r["total_km"]), (45, True, 639))          # the press at 2680 also taught it 14.2 L

    def test_the_button_makes_the_mileage_exact(self):
        with db.session() as c:
            for days, odo, l in ((40, 1000, 5), (30, 1600, 5), (20, 2100, 5)):        # never full: only the button knows
                self.fill(c, days, odo, l)
            for days, odo in ((40, 1000), (30.5, 1200), (29.9, 1400)):
                c.execute("INSERT INTO garage_reserve(at, odo, is_on) VALUES (?,?,1)", (int(time.time() - days * 86400), odo))
            r = self.range(c, 2200)
        self.assertEqual(r["kmpl"], 40.0)

    def test_200_taka_at_reserve(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            garage.add_entry(c, {"date": datetime.date.today().isoformat(), "cats": ["Fuel"], "odo": 2650, "cost": 200, "rate": 125})
            r = garage.summary(c)["fuel"]["range"]
        self.assertEqual((r["litres"], r["left_km"], r["cost"], r["carried_l"]), (1.6, 66, 200, 2.2))

    def test_never_more_than_the_tank_holds(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100), (10, 2650)):
                self.fill(c, days, odo, 13.75)
            self.fill(c, 5, 2690, 5)
            r = self.range(c, 2690)
        self.assertLessEqual(r["total_km"], 13.8 * 40 + 1)

    def test_odometer_of_an_earlier_day(self):
        with db.session() as c:
            self.assertIsNone(garage.odo_on(c, "2026-01-01"))

    def test_one_fill_says_what_is_missing(self):
        with db.session() as c:
            self.fill(c, 5, 1000, 8)
            r = self.range(c, 1100)
        self.assertEqual((r["used_km"], r["left_km"], r["need"]), (100, None, "mileage"))


class Accounts(Base):
    def test_bad_files_are_refused(self):
        with db.session() as c:
            for bad in (None, [], {}, {"aas_token": "x"}, {**LOGIN, "owner_key": ""}, {**LOGIN, "username": "../x"}):
                self.assertRaises(ValueError, accounts.add, c, bad)

    def test_add_never_shows_the_login_and_the_file_is_private(self):
        with db.session() as c:
            acc = accounts.add(c, LOGIN, "Abbu")
            self.assertNotIn("aas_et", json.dumps(accounts.listing(c)))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(accounts.path(acc)).st_mode), 0o600)

    def test_both_accounts_keep_their_tags_and_removal_keeps_mine(self):
        with db.session() as c:
            db.upsert_device(c, "mine", "Bike")
            acc = accounts.add(c, LOGIN)
            tags = accounts.mine(c, acc, [("Bike", "mine"), ("Keys", "theirs")])
            self.assertEqual(tags, [("Keys", "theirs")])          # a shared tag stays with the first account
            db.upsert_device(c, "theirs", "Keys", account=acc)
            self.assertEqual({d["id"] for d in db.list_devices(c)}, {"mine", "theirs"})
            accounts.remove(c, acc)
            self.assertFalse(os.path.exists(accounts.path(acc)))
            self.assertEqual([d["id"] for d in db.list_devices(c)], ["mine"])
            accounts.add(c, LOGIN)                                # added again: its tags are back
            self.assertEqual(len(db.list_devices(c)), 2)

    def test_real_processes_one_per_account(self):
        """The real collector with a stand-in Google library: each account sees its own tags, a removed
        account's process stops, and the children end with the main collector."""
        g = os.path.join(self.tmp.name, "gfmt")
        mods = {
            "Auth/token_cache.py": """
                import json, os
                def _get_secrets_file(): return os.path.join(os.path.dirname(__file__), 'secrets.json')
                def get_cached_value(n): return json.load(open(_get_secrets_file())).get(n)
                def set_cached_value(n, v): pass""",
            "Auth/fcm_receiver.py": """
                class FcmReceiver:
                    def register_for_location_updates(self, cb): return 'tok'""",
            "NovaApi/ListDevices/nbe_list_devices.py": """
                from Auth.token_cache import get_cached_value
                def request_device_list(): return get_cached_value('tags')""",
            "NovaApi/ExecuteAction/LocateTracker/location_request.py": "def create_location_request(*a): return a",
            "NovaApi/nova_request.py": "def nova_request(*a): raise RuntimeError('offline test')",
            "NovaApi/scopes.py": "NOVA_ACTION_API_SCOPE = 'x'",
            "NovaApi/util.py": "def generate_random_uuid(): return 'u'",
            "ProtoDecoders/decoder.py": """
                parse_device_list_protobuf = parse_device_update_protobuf = lambda x: x
                get_canonic_ids = lambda x: x""",
        }
        for name, src in mods.items():
            os.makedirs(os.path.dirname(os.path.join(g, name)), exist_ok=True)
            with open(os.path.join(g, name), "w") as f:
                f.write(textwrap.dedent(src))
        with open(os.path.join(g, "Auth", "secrets.json"), "w") as f:
            json.dump({"username": "me@gmail.com", "tags": [["Bike", "t1"]]}, f)
        with db.session() as c:
            acc = accounts.add(c, {**LOGIN, "tags": [["Keys", "t2"]]})
        env = {**os.environ, "TAGTRAIL_DB": db.DB_PATH, "TAGTRAIL_ACCOUNTS": accounts.DIR, "GFMT_DIR": g}
        env["TAGTRAIL_SKIP_NET_WAIT"] = "1"
        p = subprocess.Popen([sys.executable, "collector.py"], cwd=HERE, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def until(f, s=40):
            end = time.time() + s
            while time.time() < end:
                if f():
                    return True
                time.sleep(.3)
            return False

        def owners():
            with db.session() as c:
                return {(r["id"], r["account"]) for r in c.execute("SELECT id, account FROM devices")}

        def workers():
            return subprocess.run(["pgrep", "-f", f"collector.py --account {acc}"], capture_output=True, text=True).stdout.split()
        try:
            self.assertTrue(until(lambda: owners() == {("t1", ""), ("t2", acc)}), owners())
            self.assertEqual(len(workers()), 1)
            with db.session() as c:
                accounts.remove(c, acc)
            self.assertTrue(until(lambda: not workers()))
            with db.session() as c:
                accounts.add(c, {**LOGIN, "tags": [["Keys", "t2"]]})
            self.assertTrue(until(workers))
            p.kill()
            p.wait()
            self.assertTrue(until(lambda: not workers(), 10))
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()


if __name__ == "__main__":
    unittest.main()
