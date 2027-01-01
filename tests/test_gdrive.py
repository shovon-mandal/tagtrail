"""Google login for the Drive backup (gdrive.py, drive.py, server.py) against a stand-in for Google.
Run:  python3 -m unittest tests.test_gdrive"""
import datetime
import gzip
import json
import os
import re
import sys
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db
import drive
import garage
import gdrive
import server
from tests import test_drive

ID, SECRET = "1-sample.apps.googleusercontent.com", "sample-secret"


class Google:
    """The few calls TagTrail makes, answered as Google's pages say."""

    def __init__(self):
        self.files, self.n, self.uploads, self.seen = {}, 0, {}, []
        self.allowed, self.dead, self.busy, self.cut = False, False, 0, 0
        self.email, self.access = "me@gmail.com", "at-0"

    def new(self, meta, data=None):
        self.n += 1
        fid = f"f{self.n}"
        self.files[fid] = {"id": fid, "name": meta["name"], "parents": meta.get("parents", ["root"]), "mimeType": meta.get("mimeType", "x"),
                           "trashed": False, "data": data}
        return fid

    def hidden(self, f):
        return f["trashed"] or any(p in self.files and self.hidden(self.files[p]) for p in f["parents"])

    def __call__(self, method, url, data=None, headers=None, timeout=60):
        headers, u = headers or {}, urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        self.seen.append((method, u.path))

        def say(status, body=None, h=None):
            return status, h or {}, json.dumps(body).encode() if body is not None else b""
        if u.netloc == "oauth2.googleapis.com":
            f = dict(urllib.parse.parse_qsl(data.decode()))
            if u.path == "/revoke":
                self.dead = True
                return say(200, {})
            if f.get("client_id") != ID:
                return say(401, {"error": "invalid_client"})
            if u.path == "/device/code":
                assert f["scope"] == gdrive.SCOPE
                return say(200, {"device_code": "dc", "user_code": "ABCD-EFGH", "verification_url": "https://www.google.com/device", "expires_in": 1800, "interval": 5})
            if f.get("client_secret") != SECRET:
                return say(401, {"error": "invalid_client"})
            if f["grant_type"] == "refresh_token":
                if self.dead or f["refresh_token"] != "rt":
                    return say(400, {"error": "invalid_grant"})
                self.access = f"at-{len(self.seen)}"
                return say(200, {"access_token": self.access, "expires_in": 3599})
            if self.allowed == "no":
                return say(403, {"error": "access_denied"})
            if not self.allowed:
                return say(428, {"error": "authorization_pending"})
            return say(200, {"access_token": self.access, "refresh_token": "rt", "expires_in": 3599, "scope": gdrive.SCOPE})
        if headers.get("Authorization") != f"Bearer {self.access}":
            return say(401, {"error": {"message": "Invalid Credentials", "errors": [{"reason": "authError"}]}})
        if self.busy:
            self.busy -= 1
            return say(503, {"error": {"message": "busy"}})
        if u.path == "/drive/v3/about":
            return say(200, {"user": {"emailAddress": self.email}})
        if u.path == "/upload/drive/v3/files" and method == "POST":
            self.uploads["u"] = [json.loads(data), b"", int(headers["X-Upload-Content-Length"])]
            return say(200, None, {"Location": "https://www.googleapis.com/upload/session/u"})
        if u.path == "/upload/session/u":
            up = self.uploads["u"]
            if data:
                at = int(re.match(r"bytes (\d+)-", headers["Content-Range"])[1])
                assert at == len(up[1]), "a hole in the file"
                if self.cut:                                       # only half of this piece arrives
                    self.cut -= 1
                    data = data[:len(data) // 2]
                up[1] += data
            if len(up[1]) < up[2]:
                return say(308, None, {"Range": f"bytes=0-{len(up[1]) - 1}"} if up[1] else {})
            return say(200, {"id": self.new(up[0], up[1]), "size": str(len(up[1]))})
        if u.path == "/drive/v3/files" and method == "POST":
            return say(200, {"id": self.new(json.loads(data))})
        if u.path == "/drive/v3/files":
            found = [f for f in self.files.values() if not self.hidden(f)]
            m = re.search(r"'(\w+)' in parents", q["q"])
            found = [f for f in found if not m or m[1] in f["parents"]]
            m = re.search(r"name='([^']+)'", q["q"])
            found = [f for f in found if not m or f["name"] == m[1]]
            if "mimeType='" in q["q"]:
                found = [f for f in found if f["mimeType"] == gdrive.FOLDER]
            at = int(q.get("pageToken") or 0)                      # three a page, so paging is tested too
            out = {"files": [{"id": f["id"], "name": f["name"], **({"size": str(len(f["data"]))} if f["data"] is not None else {})} for f in found[at:at + 3]]}
            return say(200, {**out, **({"nextPageToken": str(at + 3)} if len(found) > at + 3 else {})})
        fid = u.path.rsplit("/", 1)[1]
        if fid not in self.files:
            return say(404, {"error": {"message": "File not found", "errors": [{"reason": "notFound"}]}})
        if method == "DELETE":
            del self.files[fid]
            return say(204)
        return say(200, {"id": fid, "trashed": self.hidden(self.files[fid])})

    def paths(self):
        """{folder/name: bytes} of everything still there."""
        return {f"{self.files[f['parents'][0]]['name']}/{f['name']}": f["data"] for f in self.files.values() if f["data"] is not None and not self.hidden(f)}

    def size(self):
        return sum(len(f["data"]) for f in self.files.values() if f["data"] is not None)


class Login(test_drive.Drive):
    """test_drive's board, logged in with Google. Its script stand-in is still there, for the change from one to the other."""

    def setUp(self):
        super().setUp()
        self.google = Google()
        for p in (mock.patch.object(gdrive, "_http", self.google), mock.patch.object(gdrive.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        with db.session() as c:
            db.set_settings(c, {"gdrive_script": ""})
        self.login()

    def login(self):
        with db.session() as c:
            db.set_settings(c, {"gdrive_client_id": ID, "gdrive_client_secret": SECRET, "gdrive_token": "rt"})

    def ledger(self):
        with db.session() as c:
            return json.loads(db.get_status(c)["gdrive_done"])

    def copies(self):
        return sorted(n[18:28] for n in self.google.paths() if n.startswith("database/"))

    def days(self, days, size, limit, each=None):
        test, start = self, datetime.date.today()

        class Day(datetime.date):
            @classmethod
            def today(cls):
                return cls(test.day.year, test.day.month, test.day.day)
        results = []
        with mock.patch.object(drive, "limit", limit if callable(limit) else lambda s: limit), mock.patch.object(drive.datetime, "date", Day), \
                mock.patch.object(drive.gzip, "compress", lambda data, level: b"z" * (size(self.at) if callable(size) else size)):
            for self.at in range(days):
                self.day = start + datetime.timedelta(days=self.at)
                if each:
                    each(self.at)
                path = os.path.join(self.tmp.name, f"tagtrail-{self.day.isoformat()}.db")
                with open(path, "wb") as f:
                    f.write(b"db")
                self.trash = [(d, x) for d, x in self.trash if (self.day - d).days < 30]
                results.append(drive.backup(path))
                os.remove(path)
                used = self.google.size() + sum(map(len, self.store.values())) + sum(len(x) for _, x in self.trash)
                most = limit({}) if callable(limit) else limit
                self.assertLessEqual(used, most, f"day {self.at}")
                self.assertAlmostEqual(sum(i["b"] for i in self.ledger()["sent"]), used, delta=most * .02)      # counted once
        return results

    # ---- the backup
    def test_everything_goes_and_can_be_restored(self):
        with mock.patch.object(gdrive, "CHUNK", 1000):
            self.google.cut = 2
            r = self.run_it()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["account"], "me@gmail.com")
        p = self.google.paths()
        self.assertEqual(p["files/1-card.jpg"], b"card picture")
        self.assertTrue(gzip.decompress(p["database/tagtrail-2026-12-26.db.gz"]).startswith(b"SQLite format 3"))
        self.assertIn("garage/bike-log.csv", p)
        self.assertEqual(self.calls, [])                           # the script was not asked

    def test_the_next_day_sends_only_what_is_new(self):
        self.run_it()
        card = [f["id"] for f in self.google.files.values() if f["name"] == "1-card.jpg"]
        self.run_it()
        self.assertEqual(card, [f["id"] for f in self.google.files.values() if f["name"] == "1-card.jpg"])
        names = [f["name"] for f in self.google.files.values()]
        self.assertEqual(len(names), len(set(names)))              # nothing twice, also not the folders

    def test_what_was_lost_in_drive_is_sent_again(self):
        self.run_it()
        root = next(f for f in self.google.files.values() if f["name"] == gdrive.ROOT)
        root["trashed"] = True
        self.run_it()
        self.assertIn("files/1-card.jpg", self.google.paths())

    def test_a_busy_google_is_asked_again(self):
        self.google.busy = 2
        self.assertTrue(self.run_it()["ok"])

    def test_a_login_that_ended_says_what_to_do(self):
        self.google.dead = True
        r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertIn("log in with Google again", r["why"])

    # ---- 30 days, 500 MB
    def test_with_room_exactly_the_last_30_days_stay(self):
        r = self.days(80, 10_000, 1_000_000)
        self.assertEqual(self.copies(), self.last(30))
        self.assertEqual(r[-1]["days"], 30)

    def test_tight_the_oldest_copies_go_first_and_the_newest_stays(self):
        r = self.days(80, 40_000, 1_000_000)
        self.assertLess(r[-1]["days"], 30)
        self.assertEqual({x["full"] for x in r}, {""})
        self.assertEqual(self.copies(), self.last(r[-1]["days"]))
        self.assertIn("files/1-card.jpg", self.google.paths())

    def test_a_sudden_big_copy_makes_its_own_room(self):
        r = self.days(45, lambda n: 15_000 if n < 40 else 200_000, 1_000_000)
        self.assertEqual({x["full"] for x in r}, {""})
        self.assertGreaterEqual(self.copies()[-1], (self.day - datetime.timedelta(days=1)).isoformat())

    def test_a_smaller_limit_removes_the_oldest(self):
        def most(s):
            return 1_000_000 if self.at < 40 else 300_000
        r = self.days(41, 10_000, most)
        self.assertLess(len(self.copies()), 30)
        self.assertEqual(self.copies()[-1], self.day.isoformat())
        self.assertIn("files/1-card.jpg", self.google.paths())
        self.assertEqual({x["full"] for x in r}, {""})

    def test_copies_stay_when_removing_them_would_not_help(self):
        r = self.days(19, lambda n: 10_000 if n < 11 else 2_000_000, 1_000_000)
        self.assertIn("full copy of today was not sent", r[-1]["full"])
        self.assertGreaterEqual(len(self.copies()), 5)

    # ---- from the script to the login
    def switch(self, n):
        if n == 20:
            self.login()

    def test_from_script_to_login_nothing_is_lost_or_counted_twice(self):
        with db.session() as c:
            db.set_settings(c, {"gdrive_script": test_drive.URL, "gdrive_token": ""})
        self.days(21, 10_000, 1_000_000, self.switch)
        self.assertIn("files/1-card.jpg", self.store)
        self.assertNotIn("files/1-card.jpg", self.google.paths())  # it is in this Drive already
        self.assertEqual(sum(n.startswith("database/") for n in self.store), 20)
        self.assertEqual(len(self.copies()), 1)

    def test_the_scripts_old_copies_still_go_after_30_days(self):
        with db.session() as c:
            db.set_settings(c, {"gdrive_script": test_drive.URL, "gdrive_token": ""})
        self.days(60, 10_000, 1_000_000, self.switch)
        self.assertEqual(sum(n.startswith("database/") for n in self.store), 0)
        self.assertEqual(self.copies(), self.last(30))
        self.assertIn("files/1-card.jpg", self.store)

    def test_another_account_gets_everything(self):
        with db.session() as c:
            db.set_settings(c, {"gdrive_script": test_drive.URL, "gdrive_token": ""})
        self.run_it()
        self.google.email = "other@gmail.com"
        self.login()
        self.run_it()
        self.assertIn("files/1-card.jpg", self.google.paths())
        self.assertTrue(all(i.get("id") for i in self.ledger()["sent"]))

    def from_script(self):
        with db.session() as c:
            db.set_settings(c, {"gdrive_script": test_drive.URL, "gdrive_token": ""})
        self.run_it()
        self.login()
        self.run_it()
        self.assertNotIn("files/1-card.jpg", self.google.paths())

    def script_part(self):
        with db.session() as c:
            return drive.old_folder(c)

    def test_start_fresh_makes_the_scripts_folder_unneeded(self):
        self.from_script()
        months = {n for n in self.store if re.match(r"location/.*\.csv", n) and n[18:25] < f"{datetime.date.today():%Y-%m}"}
        with db.session() as c:
            db.set_settings(c, {"retention_days": "102"})          # back to before the month of the oldest report, 70 days ago
        self.assertEqual(self.script_part()["months"], [])
        with db.session() as c:
            db.set_settings(c, {"retention_days": "70"})           # the oldest month is no longer whole on the board
        self.assertEqual(len(self.script_part()["months"]), 1)
        store = dict(self.store)
        with db.session() as c:
            self.assertTrue(garage.drive_backup(c, self.path, force=True, fresh=True)["ok"])
        self.assertEqual({n for n in store if not n.startswith("database/")} - set(self.store), set())     # nothing of the owner's is deleted
        p = self.google.paths()
        self.assertIn("files/1-card.jpg", p)
        self.assertTrue(months)
        self.assertLessEqual(months, set(p))
        self.assertIsNone(self.script_part())
        self.assertEqual(sum(i["b"] for i in self.ledger()["sent"]), self.google.size())
        n = len(p)
        self.run_it()
        self.assertEqual(len(self.google.paths()), n)              # and only once

    def test_all_deleted_in_drive_everything_goes_again_by_itself(self):
        self.from_script()
        for gone in ("trash", "for good"):
            self.store.clear()
            for i, f in list(self.google.files.items()):
                if gone == "trash":
                    f["trashed"] = True
                else:
                    del self.google.files[i]
            self.assertTrue(self.run_it()["ok"])
            p = self.google.paths()
            self.assertEqual(p["files/1-card.jpg"], b"card picture")
            self.assertTrue(any(n.startswith("database/") for n in p))
            self.assertGreaterEqual(sum(n.startswith("location/") for n in p), 2)
            self.assertIsNone(self.script_part())

    def test_logged_out_the_script_takes_over(self):
        self.run_it()
        with db.session() as c:
            db.set_settings(c, {"gdrive_script": test_drive.URL, "gdrive_token": ""})
        self.assertTrue(self.run_it()["ok"])
        self.assertIn("database/tagtrail-2026-12-26.db.gz", self.store)


# the tests of the script itself run in test_drive
for _n in dir(test_drive.Drive):
    if _n.startswith("test_") and _n not in Login.__dict__:
        setattr(Login, _n, None)


class Pages(Login):
    """The login as the page does it."""

    def setUp(self):
        super().setUp()
        with db.session() as c:
            db.set_settings(c, {"gdrive_client_id": "", "gdrive_client_secret": "", "gdrive_token": ""})
        self.web = server.app.test_client()

    def ask(self, method, path, body=None):
        r = getattr(self.web, method)(path, json=body)
        return r.status_code, r.get_json()

    def soon(self):
        """As if the few seconds between two questions are over."""
        with db.session() as c:
            p = json.loads(db.get_status(c)["gdrive_login"])
            db.set_status(c, gdrive_login=json.dumps({**p, "next": 0}))

    def test_log_in_and_out(self):
        code, j = self.ask("post", "/api/drive/login", {"client_id": ID, "client_secret": SECRET})
        self.assertEqual((code, j["user_code"], j["url"]), (200, "ABCD-EFGH", "https://www.google.com/device"))
        self.assertNotIn("device_code", j)
        self.assertEqual(self.ask("post", "/api/drive/login/check", {})[1]["state"], "waiting")
        asked = len(self.google.seen)
        self.ask("post", "/api/drive/login/check", {})             # too soon: Google is left alone
        self.assertEqual(len(self.google.seen), asked)
        self.google.allowed = True
        self.soon()
        self.assertEqual(self.ask("post", "/api/drive/login/check", {})[1], {"state": "done", "account": "me@gmail.com"})
        text = self.web.get("/api/settings").get_data(as_text=True) + self.web.get("/api/garage").get_data(as_text=True)
        for hidden in (SECRET, '"rt"', ID):
            self.assertNotIn(hidden, text)
        self.assertTrue(self.ask("get", "/api/garage")[1]["drive"]["login"])
        self.assertEqual(self.ask("delete", "/api/drive/login")[0], 200)
        self.assertTrue(self.google.dead)
        d = self.ask("get", "/api/garage")[1]["drive"]
        self.assertEqual((d["login"], d["client"]), (False, True))
        self.google.dead = False
        self.assertEqual(self.ask("post", "/api/drive/login", {})[0], 200)      # the saved key again

    def test_the_limit_is_a_setting(self):
        with db.session() as c:
            self.assertEqual(drive.limit(db.get_settings(c)), 500 * 2**20)
            db.set_status(c, gdrive_date="2026-12-26", gdrive_try=5)
        self.assertEqual(self.ask("post", "/api/settings", {"gdrive_limit_mb": "2048"})[1]["gdrive_limit_mb"], "2048")
        with db.session() as c:
            self.assertEqual(drive.limit(db.get_settings(c)), 2048 * 2**20)
            self.assertEqual(db.get_status(c)["gdrive_date"], "")          # used at the next round, not tomorrow
        for junk in ("", "abc", "5", "-1", "99999999"):
            self.assertEqual(drive.limit({"gdrive_limit_mb": junk}), 500 * 2**20)
        self.assertEqual([drive.words(n * 2**20) for n in (200, 500, 1024, 5120)], ["200 MB", "500 MB", "1 GB", "5 GB"])

    def test_start_fresh_from_the_page(self):
        self.from_script()
        self.assertTrue(self.ask("get", "/api/garage")[1]["drive"]["old"])
        with mock.patch("features.daily_backup", lambda c, force=False: self.path), \
                mock.patch.object(server.threading, "Thread", lambda target, daemon: mock.Mock(start=target)):
            self.ask("post", "/api/garage/drive", {"fresh": True})
        self.assertIn("files/1-card.jpg", self.google.paths())
        self.assertIsNone(self.ask("get", "/api/garage")[1]["drive"]["old"])

    def test_wrong_keys_and_a_refusal_are_explained(self):
        for body, word in (({"client_id": "abc", "client_secret": "x"}, "apps.googleusercontent.com"),
                           ({"client_id": "2-x.apps.googleusercontent.com", "client_secret": "x"}, "Limited Input"), ({}, "Client ID")):
            code, j = self.ask("post", "/api/drive/login", body)
            self.assertEqual(code, 400)
            self.assertIn(word, j["error"])
        self.ask("post", "/api/drive/login", {"client_id": ID, "client_secret": "wrong"})
        self.assertIn("secret does not belong", self.ask("post", "/api/drive/login/check", {})[1]["error"])
        self.ask("post", "/api/drive/login", {"client_id": ID, "client_secret": SECRET})
        self.google.allowed = "no"
        self.assertIn("refused", self.ask("post", "/api/drive/login/check", {})[1]["error"])
        self.assertEqual(self.ask("post", "/api/drive/login/check", {})[1]["state"], "none")


for _n in list(vars(Login)):
    if _n.startswith("test_"):
        setattr(Pages, _n, None)


if __name__ == "__main__":
    unittest.main()
