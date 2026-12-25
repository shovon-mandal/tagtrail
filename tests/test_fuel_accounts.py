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
                                "litres": put, "cost": 0, "rate": None})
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
        self.assertEqual((r["kmpl"], r["left_km"]), (40.0, 450))

    def test_reserve_by_itself_and_by_button(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            r = self.range(c, 2700)                               # 50 km past what the fuel does
            self.assertEqual((r["reserve"]["on"], r["reserve"]["manual"], r["reserve"]["used_km"], r["reserve"]["left_km"]), (True, False, 50, 38))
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
            self.assertGreater(r["left_km"], 180)

    def test_everything_can_be_corrected(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            r = self.range(c, 2700)
            self.assertRaises(ValueError, garage.set_reserve, c, True, 900)
            garage.set_reserve(c, True, 2680)
            r = garage.summary(c)["fuel"]
            self.assertEqual((r["range"]["reserve"]["since_odo"], r["range"]["reserve"]["used_km"]), (2680, 20))
            self.assertEqual([(x["km"], x["kmpl"]) for x in r["recent"]], [(None, None), (550, 40.0), (550, 40.0)])
            db.set_settings(c, {"fuel_kmpl": "45"})
            r = garage.summary(c)["fuel"]["range"]
            self.assertEqual((r["kmpl"], r["kmpl_own"], r["total_km"]), (45, True, 619))

    def test_the_button_makes_the_mileage_exact(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1600), (20, 2100)):        # refuelled 0, 50 and 0 km after reserve
                self.fill(c, days, odo, 13.75)
            for days, odo in ((40, 1000), (30.5, 1550), (20, 2100)):
                c.execute("INSERT INTO garage_reserve(at, odo, is_on) VALUES (?,?,1)", (int(time.time() - days * 86400), odo))
            r = self.range(c, 2200)
        self.assertEqual((r["kmpl"], r["left_km"]), (40.0, 450))

    def test_200_taka_at_reserve(self):
        with db.session() as c:
            for days, odo in ((40, 1000), (30, 1550), (20, 2100)):
                self.fill(c, days, odo, 13.75)
            garage.add_entry(c, {"date": datetime.date.today().isoformat(), "cats": ["Fuel"], "odo": 2650, "cost": 200, "rate": 125})
            r = garage.summary(c)["fuel"]["range"]
        self.assertEqual((r["litres"], r["left_km"], r["cost"], r["carried_l"]), (1.6, 64, 200, 0.0))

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
