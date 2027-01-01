"""Signing in to another Google account on the phone (phone_login.py), with a stand-in Google library.
Run:  python3 -m unittest tests.test_phone_login"""
import json
import os
import stat
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import accounts
import db
import phone_login
import server

MODS = {
    "gpsoauth.py": """
        def exchange_token(user, code, android_id):
            assert android_id == 'aid'
            if code == 'code-of-main-account': return {'Token': 'aas_et/m', 'Email': 'Me@gmail.com'}
            if code != 'good-code-1': return {'Error': 'BadAuthentication'}
            return {'Token': 'aas_et/x', 'Email': 'second@gmail.com'}""",
    "Auth/token_cache.py": """
        import json, os
        def _get_secrets_file(): return os.path.join(os.path.dirname(__file__), 'secrets.json')
        def get_cached_value(n): return json.load(open(_get_secrets_file())).get(n)
        def set_cached_value(n, v):
            d = json.load(open(_get_secrets_file())); d[n] = v
            with open(_get_secrets_file(), 'w') as f: json.dump(d, f)""",
    "Auth/fcm_receiver.py": """
        class FcmReceiver:
            def get_android_id(self): return 'aid'""",
    "KeyBackup/shared_key_request.py": """
        def get_security_domain_request_url(): return 'https://accounts.google.com/encryption/unlock/android?kdi=a+b/c=\\n'""",
    "KeyBackup/response_parser.py": """
        import json
        def get_fmdn_shared_key(k): return bytearray(json.loads(k)['finder_hw'])""",
    "SpotApi/GetEidInfoForE2eeDevices/get_owner_key.py": """
        from Auth.token_cache import get_cached_value, set_cached_value
        def get_owner_key():
            if get_cached_value('shared_key') != '0102': exit(1)          # the real one ends the process
            set_cached_value('owner_key', 'ff')""",
    "NovaApi/ListDevices/nbe_list_devices.py": "def request_device_list(): return [('Handbag', 'c1'), ('Keys', 'c2')]",
    "ProtoDecoders/decoder.py": "parse_device_list_protobuf = get_canonic_ids = lambda x: x",
}


class PhoneLogin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        g = os.path.join(self.tmp.name, "gfmt")
        for name, src in MODS.items():
            os.makedirs(os.path.dirname(os.path.join(g, name)), exist_ok=True)
            with open(os.path.join(g, name), "w") as f:
                f.write(textwrap.dedent(src))
        with open(os.path.join(g, "Auth", "secrets.json"), "w") as f:
            json.dump({"username": "me@gmail.com"}, f)
        self.old = db.DB_PATH, accounts.DIR, {k: os.environ.get(k) for k in ("GFMT_DIR", "TAGTRAIL_DB", "TAGTRAIL_ACCOUNTS")}
        db.DB_PATH = os.path.join(self.tmp.name, "t.db")
        accounts.DIR = os.path.join(self.tmp.name, "accounts")
        os.environ.update(GFMT_DIR=g, TAGTRAIL_DB=db.DB_PATH, TAGTRAIL_ACCOUNTS=accounts.DIR)
        db.init()
        self.app = server.app.test_client()

    def tearDown(self):
        db.DB_PATH, accounts.DIR, env = self.old
        for k, v in env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def post(self, path, **b):
        r = self.app.post("/api/accounts/phone" + path, json=b)
        return r.status_code, r.get_json()

    def waiting(self):
        return [n for n in os.listdir(accounts.DIR) if n.startswith("phone-")] if os.path.isdir(accounts.DIR) else []

    def test_both_steps(self):
        code, r = self.post("", code="good-code-1", consent=True)
        self.assertEqual((code, r["email"]), (200, "second@gmail.com"))
        self.assertEqual(r["url"], "https://accounts.google.com/encryption/unlock/android?kdi=a%2Bb%2Fc%3D")
        self.assertNotIn("aas_et", json.dumps(r))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(accounts.path(r["id"])).st_mode), 0o600)
        code, done = self.post("/" + r["id"], keys='{"finder_hw": [1, 2]}', label="Family")
        self.assertEqual((code, done["tags"]), (200, ["Handbag", "Keys"]))
        self.assertEqual(self.waiting(), [])
        with open(accounts.path(done["id"])) as f:
            self.assertEqual(json.load(f), {"aas_token": "aas_et/x", "username": "second@gmail.com",
                                            "shared_key": "0102", "owner_key": "ff"})
        listed = self.app.get("/api/accounts").get_json()
        self.assertEqual([(a["email"], a["label"]) for a in listed], [("me@gmail.com", ""), ("second@gmail.com", "Family")])

    def test_refused(self):
        self.assertEqual(self.post("", code="good-code-1")[0], 400)                         # no consent
        self.assertEqual(self.post("", code=None, consent=True)[0], 400)
        self.assertEqual(self.post("", code="some-wrong-code", consent=True)[0], 400)
        self.assertIn("already the main", self.post("", code="code-of-main-account", consent=True)[1]["error"])
        self.assertEqual(self.waiting(), [])

    def test_second_step_fails(self):
        for keys, why in (("{}", "no key"), ('{"finder_hw": [9]}', "could not be unlocked")):
            pid = self.post("", code="good-code-1", consent=True)[1]["id"]
            code, r = self.post("/" + pid, keys=keys)
            self.assertEqual(code, 400)
            self.assertIn(why, r["error"])
            self.assertIn("too long", self.post("/" + pid, keys='{"finder_hw": [1, 2]}')[1]["error"])   # used up
        self.assertEqual(self.post("/..%2Fsecrets", keys="{}")[0] // 100, 4)
        self.assertEqual(len(self.app.get("/api/accounts").get_json()), 1)
        self.assertEqual(self.waiting(), [])

    def add(self, **more):
        login = {"aas_token": "aas_et/n", "username": "new@gmail.com", "shared_key": "0102", **more}
        r = self.app.post("/api/accounts", json={"login": login, "consent": True})
        return r.get_json()["id"]

    def main_login(self):
        with open(accounts.main_path()) as f:
            return json.load(f)

    def old_main(self):
        with db.session() as c:
            db.upsert_device(c, "old", "Old keys")
            db.upsert_device(c, "bike", "Bike", source="gps")

    def test_change_the_main_account(self):
        self.old_main()
        acc = self.add()
        with db.session() as c:
            db.upsert_device(c, "c1", "Handbag", account=acc)
        r = self.app.post(f"/api/accounts/{acc}/main", json={"replace": True}).get_json()
        self.assertEqual([a["email"] for a in r["accounts"]], ["new@gmail.com"])
        self.assertEqual({d["id"] for d in r["devices"]}, {"bike", "c1"})           # the GPS tracker is untouched
        self.assertEqual(self.main_login()["username"], "new@gmail.com")
        self.assertEqual(os.listdir(accounts.DIR), [])                              # the old login is gone
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(accounts.main_path()).st_mode), 0o600)
        with db.session() as c:
            self.assertEqual(db.get_status(c)["restart_collector"], "1")
            self.assertEqual([d["id"] for d in db.list_archived_devices(c)], ["old"])
        back = self.add(username="me@gmail.com")                                    # the old account again: its tags return
        r = self.app.post(f"/api/accounts/{back}/main", json={"replace": True}).get_json()
        self.assertEqual({d["id"] for d in r["devices"]}, {"bike", "old"})

    def test_make_main_keeps_both(self):
        self.old_main()
        acc = self.add()
        r = self.app.post(f"/api/accounts/{acc}/main", json={}).get_json()
        self.assertEqual([a["email"] for a in r["accounts"]], ["new@gmail.com", "me@gmail.com"])
        self.assertEqual(r["accounts"][1]["tags"], ["Old keys"])
        self.assertEqual({d["id"] for d in r["devices"]}, {"bike", "old"})

    def test_a_login_that_does_not_work_changes_nothing(self):
        self.old_main()
        acc = self.add(shared_key="09")
        r = self.app.post(f"/api/accounts/{acc}/main", json={"replace": True})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.main_login(), {"username": "me@gmail.com"})
        with db.session() as c:
            self.assertNotEqual(db.get_status(c).get("restart_collector"), "1")
            self.assertEqual({d["id"] for d in db.list_devices(c)}, {"bike", "old"})
        self.assertEqual(self.waiting(), [])
        self.assertEqual(self.app.post("/api/accounts/nobody/main", json={}).status_code, 404)

    def test_left_half_way_is_deleted(self):
        pid = self.post("", code="good-code-1", consent=True)[1]["id"]
        os.utime(accounts.path(pid), (time.time() - 7200,) * 2)
        self.post("", code="some-wrong-code", consent=True)
        self.assertEqual(self.waiting(), [])


if __name__ == "__main__":
    unittest.main()
